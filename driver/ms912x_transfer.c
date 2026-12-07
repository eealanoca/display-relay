// SPDX-License-Identifier: GPL-2.0-only

#include <asm/byteorder.h>
#if __has_include(<linux/unaligned.h>)
#include <linux/unaligned.h>
#else
#include <asm/unaligned.h>
#endif
#include <linux/completion.h>
#include <linux/dma-buf.h>
#include <linux/dma-direction.h>
#include <linux/iosys-map.h>
#include <linux/jiffies.h>
#include <linux/kernel.h>
#include <linux/math.h>
#include <linux/minmax.h>
#include <linux/moduleparam.h>
#include <linux/once.h>
#include <linux/scatterlist.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/timer.h>
#include <linux/usb.h>
#include <linux/vmalloc.h>
#include <linux/workqueue.h>

#include <drm/drm_drv.h>
#include <drm/drm_framebuffer.h>
#include <drm/drm_gem_framebuffer_helper.h>
#include <drm/drm_print.h>

#include "ms912x.h"
#include "ms912x_pixels.h"

static void ms912x_request_timeout(struct timer_list *t)
{
	struct ms912x_usb_request *request =
		container_of(t, struct ms912x_usb_request, timer);

	usb_sg_cancel(&request->sgr);
}

static int ms912x_send_request(struct ms912x_usb_request *request)
{
	struct ms912x_device *ms912x = request->ms912x;
	struct usb_device *usbdev = interface_to_usbdev(ms912x->intf);
	struct usb_sg_request *sgr = &request->sgr;
	struct sg_table *table = &request->transfer_sgt;
	struct scatterlist *next = table->sgl;
	unsigned int entries = table->orig_nents;
	size_t remaining = request->transfer_len;
	size_t limit = remaining;
	unsigned long deadline = jiffies + msecs_to_jiffies(5000);

	request->transferred = 0;
	if (!remaining || remaining > request->transfer_capacity)
		return -EINVAL;
	if (usbdev->speed == USB_SPEED_HIGH && ms912x->use_bulk_chunks)
		limit = SZ_64K;

	/*
	 * Some USB 2 adapters stall on large bulk requests. In recovery mode,
	 * use page-aligned chunks with one deadline and the original trailer.
	 */
	while (remaining) {
		struct scatterlist *first = next, *last = NULL;
		size_t length = 0;
		unsigned int nents = 0, last_size = 0, saved_length;
		bool expired;
		int ret;

		while (next && nents < entries && length < remaining) {
			size_t size = min_t(size_t, next->length, remaining - length);

			if (!size || size > limit - length)
				break;
			length += size;
			last_size = size;
			last = next;
			next = sg_next(next);
			nents++;
		}
		if (!last)
			return -EINVAL;
		if (time_after_eq(jiffies, deadline))
			return -ETIMEDOUT;

		/* Map only the bytes used by this chunk. */
		saved_length = last->length;
		last->length = last_size;
		ret = usb_sg_init(sgr, usbdev, ms912x->bulk_pipe, 0, first, nents,
				  length, GFP_KERNEL);
		if (ret) {
			last->length = saved_length;
			return ret;
		}

		mod_timer(&request->timer, deadline);
		usb_sg_wait(sgr);
		expired = !timer_delete_sync(&request->timer);
		last->length = saved_length;
		request->transferred += sgr->bytes;

		if (expired && sgr->status == -ECONNRESET)
			return -ETIMEDOUT;
		if (sgr->status < 0)
			return sgr->status;
		if (sgr->bytes != length)
			return -EIO;

		entries -= nents;
		remaining -= length;
	}

	return 0;
}

static void ms912x_request_work(struct work_struct *work)
{
	struct ms912x_usb_request *request =
		container_of(work, struct ms912x_usb_request, work);
	struct ms912x_device *ms912x = request->ms912x;
	int idx, ret;

	if (!drm_dev_enter(&ms912x->drm, &idx))
		goto complete;

	/* A partial frame prepared before a failed upload may omit lost pixels. */
	if (ms912x->stream_dirty && !request->full_refresh) {
		atomic_set(&ms912x->needs_full_refresh, 1);
		goto dev_exit;
	}

	ret = ms912x_send_request(request);
	if (ret == -ETIMEDOUT)
		ms912x->use_bulk_chunks = true;
	if ((ret == -ETIMEDOUT || ret == -EPIPE) &&
	    !ms912x->bulk_recovery_attempted) {
		struct usb_device *udev = interface_to_usbdev(ms912x->intf);
		int clear_ret;

		ms912x->bulk_recovery_attempted = true;
		drm_err_ratelimited(&ms912x->drm,
				    "bulk transfer interrupted: %d (%zu/%zu bytes), clearing endpoint\n",
				    ret, request->transferred, request->transfer_len);
		/* The previous request has drained. Keep the USB interface bound. */
		clear_ret = usb_clear_halt(udev, ms912x->bulk_pipe);
		if (clear_ret == -ENODEV || clear_ret == -ESHUTDOWN)
			ret = clear_ret;
		else if (clear_ret)
			drm_err_ratelimited(&ms912x->drm,
					    "failed to clear bulk endpoint: %d\n", clear_ret);
		else if (request->full_refresh)
			ret = ms912x_send_request(request);
	}

	if (!ret) {
		ms912x->stream_dirty = false;
		ms912x->bulk_recovery_attempted = false;
	} else if (ret != -ENODEV && ret != -ESHUTDOWN) {
		ms912x->stream_dirty = true;
		atomic_set(&ms912x->needs_full_refresh, 1);
		drm_err_ratelimited(&ms912x->drm,
				    "failed to send framebuffer: %d (%zu/%zu bytes)\n",
				    ret, request->transferred, request->transfer_len);
	}
dev_exit:
	drm_dev_exit(idx);
complete:
	complete(&request->done);
}

void ms912x_free_request(struct ms912x_usb_request *request)
{
	if (!request->transfer_buffer)
		return;

	timer_shutdown_sync(&request->timer);
	kvfree(request->line_buffer);
	sg_free_table(&request->transfer_sgt);
	vfree(request->transfer_buffer);
	request->transfer_buffer = NULL;
	request->line_buffer = NULL;
}

static u64 ms912x_red_chroma[256];
static u64 ms912x_green_chroma[256];
static u64 ms912x_blue_chroma[256];

static inline u64 ms912x_pack_chroma(s32 u, s32 v)
{
	/* Add signed contributions modulo 2^64. Once the offset is added,
	 * the final U and V each fit in their own unsigned 32-bit lane.
	 */
	return (u64)u + ((u64)v << 32);
}

static void ms912x_init_chroma_tables(void)
{
	int i;

	for (i = 0; i < ARRAY_SIZE(ms912x_red_chroma); i++) {
		ms912x_red_chroma[i] = ms912x_pack_chroma(-9676 * i, 28672 * i);
		ms912x_green_chroma[i] = ms912x_pack_chroma(-18996 * i, -24009 * i);
		ms912x_blue_chroma[i] = ms912x_pack_chroma(28672 * i, -4663 * i);
	}
}

int ms912x_init_request(struct ms912x_device *ms912x,
			struct ms912x_usb_request *request, size_t len)
{
	int ret;
	unsigned int i, num_pages;
	void *data;
	struct page **pages;
	void *ptr;
	__le32 *line_buffer;

	DO_ONCE(ms912x_init_chroma_tables);

	data = vmalloc_32(len);
	if (!data)
		return -ENOMEM;

	num_pages = DIV_ROUND_UP(len, PAGE_SIZE);
	pages = kvmalloc_array(num_pages, sizeof(*pages), GFP_KERNEL);
	if (!pages) {
		ret = -ENOMEM;
		goto err_vfree;
	}

	for (i = 0, ptr = data; i < num_pages; i++, ptr += PAGE_SIZE)
		pages[i] = vmalloc_to_page(ptr);
	ret = sg_alloc_table_from_pages_segment(&request->transfer_sgt, pages,
						num_pages, 0, len, SZ_64K,
						GFP_KERNEL);
	kvfree(pages);
	if (ret)
		goto err_vfree;

	line_buffer = kvmalloc_array(MS912X_MAX_WIDTH, sizeof(*line_buffer),
				    GFP_KERNEL);
	if (!line_buffer) {
		ret = -ENOMEM;
		goto err_sg_free;
	}
	request->transfer_buffer = data;
	request->transfer_capacity = len;
	request->line_buffer = line_buffer;
	request->ms912x = ms912x;

	init_completion(&request->done);
	complete(&request->done);
	timer_setup(&request->timer, ms912x_request_timeout, 0);
	INIT_WORK(&request->work, ms912x_request_work);
	return 0;

err_sg_free:
	sg_free_table(&request->transfer_sgt);
err_vfree:
	vfree(data);
	return ret;
}

static inline unsigned int ms912x_rgb_to_y(unsigned int r, unsigned int g,
					   unsigned int b)
{
	const unsigned int luma = (16 << 16) + 16763 * r + 32904 * g + 6391 * b;

	return luma >> 16;
}

static inline u64 ms912x_rgb_to_chroma(unsigned int r, unsigned int g,
				       unsigned int b)
{
	return ms912x_pack_chroma(128 << 16, 128 << 16) + ms912x_red_chroma[r] +
	       ms912x_green_chroma[g] + ms912x_blue_chroma[b];
}

static void ms912x_xrgb_to_yuv422_line(u8 *transfer_buffer,
				       const __le32 *pixels, unsigned int width)
{
	unsigned int i;
	unsigned int pixel1, pixel2;
	unsigned int r1, g1, b1, r2, g2, b2;
	unsigned int v, y1, u, y2;
	u64 chroma1, chroma2;

	for (i = 0; i < width; i += 2) {
		pixel1 = le32_to_cpup(&pixels[i]);
		pixel2 = le32_to_cpup(&pixels[i + 1]);

		r1 = (pixel1 >> 16) & 0xff;
		g1 = (pixel1 >> 8) & 0xff;
		b1 = pixel1 & 0xff;
		r2 = (pixel2 >> 16) & 0xff;
		g2 = (pixel2 >> 8) & 0xff;
		b2 = pixel2 & 0xff;

		y1 = ms912x_rgb_to_y(r1, g1, b1);
		y2 = ms912x_rgb_to_y(r2, g2, b2);

		chroma1 = ms912x_rgb_to_chroma(r1, g1, b1);
		chroma2 = ms912x_rgb_to_chroma(r2, g2, b2);
		/* Truncate each component before averaging the pixel pair. */
		u = (((u32)chroma1 >> 16) + ((u32)chroma2 >> 16)) / 2;
		v = ((chroma1 >> 48) + (chroma2 >> 48)) / 2;

		put_unaligned_le32(u | y1 << 8 | v << 16 | y2 << 24,
				   transfer_buffer + 2 * i);
	}
}

static const u8 ms912x_end_of_buffer[] = { 0xff, 0xc0, 0x00, 0x00,
				    0x00, 0x00, 0x00, 0x00 };

static void ms912x_fb_xrgb8888_to_yuv422(void *dst,
				       const struct iosys_map *src,
				       unsigned int pitch,
				       const struct drm_rect *rect,
				       __le32 *temp_buffer)
{
	struct ms912x_frame_update_header *header = dst;
	struct iosys_map fb_map =
		IOSYS_MAP_INIT_OFFSET(src, rect->y1 * pitch + rect->x1 * 4);
	u32 position, dimensions;
	int i, width = drm_rect_width(rect);

	header->marker = cpu_to_be16(0xff00);
	position = ((rect->x1 & 0xfff) << 12) | (rect->y1 & 0xfff);
	dimensions = ((width & 0xfff) << 12) |
		     (drm_rect_height(rect) & 0xfff);
	header->position[0] = position >> 16;
	header->position[1] = position >> 8;
	header->position[2] = position;
	header->dimensions[0] = dimensions >> 16;
	header->dimensions[1] = dimensions >> 8;
	header->dimensions[2] = dimensions;
	dst += sizeof(*header);

	for (i = rect->y1; i < rect->y2; i++) {
		const __le32 *pixels = temp_buffer;

		if (temp_buffer)
			iosys_map_memcpy_from(temp_buffer, &fb_map, 0, width * 4);
		else
			pixels = fb_map.vaddr;
		ms912x_xrgb_to_yuv422_line(dst, pixels, width);
		iosys_map_incr(&fb_map, pitch);
		dst += width * 2;
	}

	memcpy(dst, ms912x_end_of_buffer, sizeof(ms912x_end_of_buffer));
}

static const struct drm_rect empty_damage = {
	.x1 = INT_MAX,
	.y1 = INT_MAX,
};

static bool pixel_diff = true;
module_param(pixel_diff, bool, 0444);
MODULE_PARM_DESC(pixel_diff,
		 "Compare exact RGB pixels to avoid redundant USB 2 transfers (default Y)");

static void ms912x_free_pixel_cache(void *cache)
{
	kvfree(cache);
}

void ms912x_init_pixel_cache(struct ms912x_device *ms912x)
{
	__le32 *cache;

	if (!pixel_diff || interface_to_usbdev(ms912x->intf)->speed != USB_SPEED_HIGH)
		return;

	/* The extra row is working space before claiming a USB request. */
	cache = kvmalloc_array(MS912X_MAX_WIDTH * (MS912X_MAX_HEIGHT + 1),
			      sizeof(*cache), GFP_KERNEL);
	if (cache && !devm_add_action_or_reset(&ms912x->intf->dev,
					       ms912x_free_pixel_cache, cache))
		ms912x->pixel_cache = cache;
}

void ms912x_reset_damage(struct ms912x_device *ms912x)
{
	ms912x->update_rect = empty_damage;
	ms912x->pending_rect = empty_damage;
	ms912x->unscanned_rect = empty_damage;
	ms912x->cache_width = 0;
	ms912x->cache_height = 0;
	atomic_set(&ms912x->needs_full_refresh, 1);
}

static void ms912x_merge_damage(struct drm_rect *damage,
				 const struct drm_rect *extra)
{
	if (!drm_rect_visible(extra))
		return;

	damage->x1 = min(damage->x1, extra->x1);
	damage->y1 = min(damage->y1, extra->y1);
	damage->x2 = max(damage->x2, extra->x2);
	damage->y2 = max(damage->y2, extra->y2);
}

static void ms912x_capture_pixels(struct ms912x_device *ms912x,
				  struct drm_framebuffer *fb,
				  const struct iosys_map *map,
				  const struct drm_rect *full)
{
	struct drm_rect scan = ms912x->unscanned_rect;
	struct drm_rect changed = empty_damage;
	__le32 *line = ms912x->pixel_cache + MS912X_MAX_WIDTH * MS912X_MAX_HEIGHT;
	unsigned int width, y;

	if (ms912x->cache_width != full->x2 || ms912x->cache_height != full->y2) {
		for (y = 0; y < full->y2; y++)
			iosys_map_memcpy_from(ms912x->pixel_cache + y * MS912X_MAX_WIDTH,
					      map, y * fb->pitches[0], full->x2 * 4);
		ms912x->cache_width = full->x2;
		ms912x->cache_height = full->y2;
		ms912x->pending_rect = *full;
		return;
	}

	if (!drm_rect_intersect(&scan, full))
		return;

	width = drm_rect_width(&scan);
	for (y = scan.y1; y < scan.y2; y++) {
		__le32 *cached = ms912x->pixel_cache + y * MS912X_MAX_WIDTH + scan.x1;
		unsigned int left, right;
		struct drm_rect row;

		iosys_map_memcpy_from(line, map, y * fb->pitches[0] + scan.x1 * 4,
				      width * 4);
		if (!ms912x_update_line(cached, line, width, &left, &right))
			continue;
		row = DRM_RECT_INIT(scan.x1 + left, y, right - left, 1);
		ms912x_merge_damage(&changed, &row);
	}
	ms912x_merge_damage(&ms912x->pending_rect, &changed);
}

static bool ms912x_can_cache(const struct ms912x_device *ms912x,
			     const struct drm_framebuffer *fb,
			     const struct drm_rect *full)
{
	return ms912x->pixel_cache && full->x1 == 0 && full->y1 == 0 &&
	       drm_rect_visible(full) && !(full->x2 & 1) &&
	       full->x2 <= MS912X_MAX_WIDTH && full->y2 <= MS912X_MAX_HEIGHT &&
	       full->x2 <= fb->width && full->y2 <= fb->height;
}

static struct ms912x_usb_request *
ms912x_claim_request(struct ms912x_device *ms912x)
{
	struct ms912x_usb_request *newest =
		&ms912x->requests[!ms912x->current_request];
	struct ms912x_usb_request *next =
		&ms912x->requests[ms912x->current_request];

	/*
	 * An ordered queue keeps uploads in frame order. Replace a queued upload
	 * with newer pixels while retaining its changes and the preceding upload.
	 * cancel_work() leaves a running upload alone.
	 */
	if (cancel_work(&newest->work)) {
		ms912x_merge_damage(&ms912x->pending_rect, &newest->damage);
		ms912x->update_rect = newest->previous_damage;
		ms912x->current_request = !ms912x->current_request;
		return newest;
	}

	/* The next buffer can still be finishing as the latest upload starts. */
	if (wait_for_completion_timeout(&next->done, 1))
		return next;

	return NULL;
}

void ms912x_fb_send_rect(struct drm_framebuffer *fb,
			 const struct iosys_map *map,
			 const struct drm_rect *damage,
			 const struct drm_rect *full)
{
	struct ms912x_device *ms912x = to_ms912x(fb->dev);
	struct drm_device *drm = &ms912x->drm;
	struct ms912x_usb_request *request;
	struct drm_rect upload;
	struct iosys_map cached_map;
	unsigned int pitch = fb->pitches[0];
	__le32 *line;
	bool cached;
	int idx, width;

	if (!drm_dev_enter(drm, &idx))
		return;

	if (damage)
		ms912x_merge_damage(&ms912x->unscanned_rect, damage);
	if (!drm_rect_visible(&ms912x->unscanned_rect) &&
	    !drm_rect_visible(&ms912x->pending_rect) &&
	    !atomic_read(&ms912x->needs_full_refresh))
		goto dev_exit;

	if (atomic_xchg(&ms912x->needs_full_refresh, 0))
		ms912x->pending_rect = *full;

	/* Keep the cache valid when a full repaint is followed by sparse changes. */
	cached = ms912x_can_cache(ms912x, fb, full);
	if (cached) {
		if (drm_gem_fb_begin_cpu_access(fb, DMA_FROM_DEVICE) < 0)
			goto dev_exit;
		/* A ready upload can start while this potentially slow copy runs. */
		ms912x_capture_pixels(ms912x, fb, map, full);
		drm_gem_fb_end_cpu_access(fb, DMA_FROM_DEVICE);
		iosys_map_set_vaddr(&cached_map, ms912x->pixel_cache);
		map = &cached_map;
		pitch = MS912X_MAX_WIDTH * sizeof(*ms912x->pixel_cache);
	} else {
		ms912x->cache_width = 0;
		ms912x->cache_height = 0;
		ms912x_merge_damage(&ms912x->pending_rect, &ms912x->unscanned_rect);
	}
	ms912x->unscanned_rect = empty_damage;
	/* An unchanged image does not need to flip either device buffer. */
	if (!drm_rect_visible(&ms912x->pending_rect))
		goto dev_exit;

	request = ms912x_claim_request(ms912x);
	if (!request)
		goto dev_exit;
	line = cached ? NULL : request->line_buffer;

	upload = ms912x->pending_rect;
	/* The other device buffer still needs the previous upload's changes. */
	ms912x_merge_damage(&upload, &ms912x->update_rect);
	if (!drm_rect_intersect(&upload, full))
		goto release_request;

	/* UYVY stores pixels in pairs. Expand damage to a complete pair. */
	upload.x1 = ALIGN_DOWN(upload.x1, 2);
	upload.x2 = min_t(int, ALIGN(upload.x2, 2), fb->width);
	width = drm_rect_width(&upload);
	if (!drm_rect_visible(&upload) || upload.x1 < 0 || upload.y1 < 0 ||
	    width > MS912X_MAX_WIDTH || drm_rect_height(&upload) > MS912X_MAX_HEIGHT ||
	    (width & 1) || upload.y2 > fb->height)
		goto release_request;

	if (!cached && drm_gem_fb_begin_cpu_access(fb, DMA_FROM_DEVICE) < 0)
		goto release_request;

	ms912x_fb_xrgb8888_to_yuv422(request->transfer_buffer, map, pitch,
				       &upload, line);

	if (!cached)
		drm_gem_fb_end_cpu_access(fb, DMA_FROM_DEVICE);

	request->transfer_len = width * 2 * drm_rect_height(&upload) + MS912X_FRAME_OVERHEAD;
	request->previous_damage = ms912x->update_rect;
	request->damage = ms912x->pending_rect;
	request->full_refresh = drm_rect_equals(&request->damage, full);
	queue_work(ms912x->workqueue, &request->work);
	ms912x->update_rect = ms912x->pending_rect;
	ms912x->pending_rect = empty_damage;
	ms912x->current_request = !ms912x->current_request;
	goto dev_exit;

release_request:
	complete(&request->done);
dev_exit:
	drm_dev_exit(idx);
}
