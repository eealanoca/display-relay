// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

/* Use the UAPI byte-order implementation when testing outside kbuild. */
#define cpu_to_le32 __cpu_to_le32
#include "../driver/ms912x_pixels.h"

enum { WIDTH = 1920, HEIGHT = 1080, FRAME_OVERHEAD = 16 };

static uint32_t rng = 0xb773b907;

static uint32_t random_pixel(void)
{
	rng ^= rng << 13;
	rng ^= rng >> 17;
	rng ^= rng << 5;
	return rng;
}

static void test_changed_pixels(void)
{
	__le32 cached[WIDTH], source[WIDTH];

	for (unsigned int trial = 0; trial < 2000; trial++) {
		unsigned int width = random_pixel() % (WIDTH + 1);
		unsigned int expected_left = width, expected_right = 0;
		unsigned int left = 0, right = 0;

		for (unsigned int x = 0; x < width; x++) {
			uint32_t before = random_pixel();
			uint32_t after = before ^ (random_pixel() & 0xff000000);

			if (!(random_pixel() % 113)) {
				after ^= 0x00010000;
				if (expected_left == width)
					expected_left = x;
				expected_right = x + 1;
			}
			cached[x] = cpu_to_le32(before);
			source[x] = cpu_to_le32(after);
		}

		bool changed = ms912x_update_line(cached, source, width, &left, &right);
		assert(changed == (expected_right != 0));
		if (changed)
			assert(left == expected_left && right == expected_right);
		for (unsigned int x = 0; x < width; x++)
			assert(!((cached[x] ^ source[x]) & cpu_to_le32(0x00ffffff)));
		assert(!ms912x_update_line(cached, source, width, &left, &right));
	}
}

struct region {
	unsigned int left, right, top, bottom;
};

static void include_region(struct region *target, const struct region *part)
{
	if (part->left >= part->right || part->top >= part->bottom)
		return;
	if (part->left < target->left)
		target->left = part->left;
	if (part->right > target->right)
		target->right = part->right;
	if (part->top < target->top)
		target->top = part->top;
	if (part->bottom > target->bottom)
		target->bottom = part->bottom;
}

static size_t region_payload(const struct region *region)
{
	if (region->left >= region->right || region->top >= region->bottom)
		return 0;
	unsigned int left = region->left & ~1U;
	unsigned int right = (region->right + 1) & ~1U;

	return (right - left) * (region->bottom - region->top) * 2 + FRAME_OVERHEAD;
}

static void test_full_screen_damage(void)
{
	__le32 *cached = calloc(WIDTH * HEIGHT, sizeof(*cached));
	__le32 *source = calloc(WIDTH * HEIGHT, sizeof(*source));
	struct region previous = {WIDTH, 0, HEIGHT, 0};
	size_t original = 0, filtered = 0;
	const unsigned int frames = 120;
	clock_t started = clock();
	assert(cached && source);

	for (unsigned int frame = 0; frame < frames; frame++) {
		/* Simulate a compositor declaring full damage for an animated tile. */
		for (unsigned int y = 430; y < 478; y++) {
			for (unsigned int x = 900; x < 996; x++)
				source[y * WIDTH + x] = cpu_to_le32(frame + 1);
		}

		struct region changed = {WIDTH, 0, HEIGHT, 0};
		for (unsigned int y = 0; y < HEIGHT; y++) {
			unsigned int left, right;

			if (ms912x_update_line(cached + y * WIDTH, source + y * WIDTH, WIDTH,
					       &left, &right)) {
				struct region row = {left, right, y, y + 1};
				include_region(&changed, &row);
			}
		}
		assert(changed.left == 900 && changed.right == 996);
		assert(changed.top == 430 && changed.bottom == 478);
		struct region upload = changed;
		include_region(&upload, &previous);
		filtered += region_payload(&upload);
		original += WIDTH * HEIGHT * 2 + FRAME_OVERHEAD;
		previous = changed;
	}

	assert(filtered == frames * (96 * 48 * 2 + FRAME_OVERHEAD));
	assert(!memcmp(cached, source, WIDTH * HEIGHT * sizeof(*cached)));
	printf("Synthetic 1080p: full upload %zu B/frame; exact 96x48 damage %zu B/frame\n",
	       original / frames, filtered / frames);
	printf("Cached CPU scan: %.2f ms/frame in this run\n",
	       (double)(clock() - started) * 1000 / CLOCKS_PER_SEC / frames);
	free(source);
	free(cached);
}

int main(void)
{
	test_changed_pixels();
	test_full_screen_damage();
	return 0;
}
