/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef MS912X_PIXELS_H
#define MS912X_PIXELS_H

#include <asm/byteorder.h>
#include <linux/string.h>
#include <linux/types.h>

/* The unused X byte can differ without changing the transmitted image. */
static inline bool ms912x_update_line(__le32 *cached, const __le32 *pixels,
				     unsigned int width, unsigned int *left,
				     unsigned int *right)
{
	const __le32 rgb_mask = cpu_to_le32(0x00ffffff);
	unsigned int start = 0, end = width;

	if (!memcmp(cached, pixels, width * sizeof(*pixels)))
		return false;

	while (start < end && !((cached[start] ^ pixels[start]) & rgb_mask))
		start++;
	if (start == end)
		return false;
	while (end > start + 1 && !((cached[end - 1] ^ pixels[end - 1]) & rgb_mask))
		end--;

	memcpy(cached + start, pixels + start, (end - start) * sizeof(*pixels));
	*left = start;
	*right = end;
	return true;
}

#endif
