// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdlib.h>

#define cpu_to_le32 __cpu_to_le32
#include "../driver/ms912x_pixels.h"

#define MS912X_MAX_WIDTH 1920
#define MS912X_MAX_HEIGHT 1200
#define MS912X_FRAME_OVERHEAD 16
#define USB_SPEED_HIGH 1
#define DMA_FROM_DEVICE 1
#define GFP_KERNEL 0
#define module_param(name, type, permissions)
#define MODULE_PARM_DESC(name, description)
#define min(a, b) ((a) < (b) ? (a) : (b))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define min_t(type, a, b) min((type)(a), (type)(b))
#define ALIGN_DOWN(value, alignment) ((value) & ~((alignment) - 1))
#define ALIGN(value, alignment) ALIGN_DOWN((value) + (alignment) - 1, (alignment))
#define DRM_RECT_INIT(x, y, width, height) (struct drm_rect){x, y, (x) + (width), (y) + (height)}

struct usb_device { int speed; };
struct usb_interface { struct usb_device *usb; int dev; };
struct drm_rect { int x1, y1, x2, y2; };
struct drm_device { int unused; };
struct drm_framebuffer {
	struct drm_device *dev;
	unsigned int width, height, pitches[1];
};
struct iosys_map { void *vaddr; };
struct work_struct { int unused; };
struct ms912x_usb_request {
	void *transfer_buffer;
	size_t transfer_len;
	struct work_struct work;
	int done;
	__le32 *line_buffer;
	struct drm_rect damage, previous_damage;
	bool full_refresh;
};
struct ms912x_device {
	struct drm_device drm;
	struct usb_interface *intf;
	void *workqueue;
	struct drm_rect update_rect, pending_rect, unscanned_rect;
	int needs_full_refresh;
	__le32 *pixel_cache;
	int cache_width, cache_height;
	unsigned int dense_bypass;
	int current_request;
	struct ms912x_usb_request requests[2];
};

#define drm_rect_width(rect) ((rect)->x2 - (rect)->x1)
#define drm_rect_height(rect) ((rect)->y2 - (rect)->y1)
#define to_ms912x(drm) ((struct ms912x_device *)(drm))
#define interface_to_usbdev(interface) ((interface)->usb)

static bool drm_rect_visible(const struct drm_rect *rect)
{
	return drm_rect_width(rect) > 0 && drm_rect_height(rect) > 0;
}

static bool drm_rect_equals(const struct drm_rect *rect, const struct drm_rect *other)
{
	return rect->x1 == other->x1 && rect->y1 == other->y1 &&
	       rect->x2 == other->x2 && rect->y2 == other->y2;
}

static bool drm_rect_intersect(struct drm_rect *rect, const struct drm_rect *clip)
{
	rect->x1 = max(rect->x1, clip->x1);
	rect->y1 = max(rect->y1, clip->y1);
	rect->x2 = min(rect->x2, clip->x2);
	rect->y2 = min(rect->y2, clip->y2);
	return drm_rect_visible(rect);
}

#define kvmalloc_array(count, size, flags) calloc(count, size)
#define kvfree(pointer) free(pointer)
static int devm_add_action_or_reset(int *dev, void (*action)(void *), void *ptr)
{
	(void)dev;
	(void)action;
	(void)ptr;
	return 0;
}

static void atomic_set(int *ptr, int value) { *ptr = value; }
static int atomic_read(int *ptr) { return *ptr; }
static int atomic_xchg(int *ptr, int value)
{
	int old = *ptr;

	*ptr = value;
	return old;
}

#define drm_dev_enter(device, index) ((void)(device), *(index) = 0, true)
#define drm_dev_exit(index) ((void)(index))
#define drm_gem_fb_begin_cpu_access(fb, flags) (0)
#define drm_gem_fb_end_cpu_access(fb, flags) ((void)(fb))
#define iosys_map_set_vaddr(map, addr) ((map)->vaddr = (addr))
static void iosys_map_memcpy_from(void *dst, const struct iosys_map *map,
				 size_t offset, size_t len)
{
	memcpy(dst, (const unsigned char *)map->vaddr + offset, len);
}

/* Model a USB worker that sends every queued buffer before the next frame. */
#define cancel_work(work) false
#define wait_for_completion_timeout(done, timeout) true
#define complete(done) ((void)(done))
static size_t upload_bytes;
static bool queue_work(void *queue, struct work_struct *work)
{
	struct ms912x_usb_request *request =
		(void *)((char *)work - offsetof(struct ms912x_usb_request, work));

	(void)queue;
	assert(upload_bytes == 0);
	upload_bytes = request->transfer_len;
	return true;
}

static void ms912x_fb_xrgb8888_to_yuv422(void *dst, const struct iosys_map *map,
				      unsigned int pitch, const struct drm_rect *rect,
				      __le32 *line)
{
	(void)dst;
	(void)map;
	(void)pitch;
	(void)rect;
	(void)line;
}

#include "frame_damage.inc"

enum { WIDTH = 1920, HEIGHT = 1080, STRIDE = WIDTH + 16 };
static const struct drm_rect full = DRM_RECT_INIT(0, 0, WIDTH, HEIGHT);

static size_t submit_frame(struct drm_framebuffer *fb, const struct iosys_map *map)
{
	/* The compositor reports full damage on each frame, including no changes. */
	upload_bytes = 0;
	ms912x_fb_send_rect(fb, map, &full, &full);
	return upload_bytes;
}

static void paint(__le32 *pixels, const struct drm_rect *rect, __le32 color)
{
	for (int y = rect->y1; y < rect->y2; y++)
		for (int x = rect->x1; x < rect->x2; x++)
			pixels[y * STRIDE + x] = color;
}

int main(void)
{
	const struct drm_rect tile = DRM_RECT_INIT(900, 430, 96, 48);
	const struct drm_rect top_tile = DRM_RECT_INIT(4, 2, 2, 1);
	const struct drm_rect bottom_tile = DRM_RECT_INIT(WIDTH - 4, HEIGHT - 2, 2, 1);
	const size_t full_bytes = WIDTH * HEIGHT * 2 + MS912X_FRAME_OVERHEAD;
	const size_t tile_bytes = 96 * 48 * 2 + MS912X_FRAME_OVERHEAD;
	const size_t corner_union_bytes = (WIDTH - 6) * (HEIGHT - 3) * 2 + MS912X_FRAME_OVERHEAD;
	const size_t pair_bytes = 4 + MS912X_FRAME_OVERHEAD;
	struct usb_device usb = { .speed = USB_SPEED_HIGH };
	struct usb_interface intf = { .usb = &usb };
	struct ms912x_device device = { .intf = &intf };
	struct drm_framebuffer fb = {
		.dev = &device.drm, .width = WIDTH, .height = HEIGHT, .pitches = {STRIDE * 4},
	};
	__le32 *pixels = calloc(STRIDE * HEIGHT, sizeof(*pixels));
	struct iosys_map map = { .vaddr = pixels };

	assert(pixels);
	ms912x_init_pixel_cache(&device);
	assert(device.pixel_cache);
	ms912x_reset_damage(&device);
	assert(submit_frame(&fb, &map) == full_bytes);
	assert(submit_frame(&fb, &map) == 0);

	paint(pixels, &full, cpu_to_le32(0x00112233));
	assert(submit_frame(&fb, &map) == full_bytes);
	/* The alternate device buffer still needs the preceding full repaint. */
	paint(pixels, &tile, cpu_to_le32(0x00440000));
	assert(submit_frame(&fb, &map) == full_bytes);
	for (unsigned int frame = 1; frame <= 5; frame++) {
		paint(pixels, &tile, cpu_to_le32(0x00440000 + frame));
		assert(submit_frame(&fb, &map) == tile_bytes);
	}
	assert(submit_frame(&fb, &map) == 0);

	/* Distant changes need a wide rectangle, but each bank only needs it once. */
	paint(pixels, &top_tile, cpu_to_le32(0x00123000));
	paint(pixels, &bottom_tile, cpu_to_le32(0x00123000));
	assert(submit_frame(&fb, &map) == corner_union_bytes);
	assert(submit_frame(&fb, &map) == 0);
	paint(pixels, &top_tile, cpu_to_le32(0x00123001));
	assert(submit_frame(&fb, &map) == corner_union_bytes);
	paint(pixels, &top_tile, cpu_to_le32(0x00123002));
	assert(submit_frame(&fb, &map) == pair_bytes);

	free(device.pixel_cache);
	free(pixels);
}
