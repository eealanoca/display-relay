// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>

#define GFP_KERNEL 0
#define SZ_64K 65536
#define USB_SPEED_HIGH 3
#define USB_SPEED_SUPER 5
#define msecs_to_jiffies(ms) (ms)
#define time_after_eq(now, expires) ((long)((now) - (expires)) >= 0)
#define min_t(type, a, b) ((type)(a) < (type)(b) ? (type)(a) : (type)(b))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define for_each_sg(sgl, sg, n, i) \
    for ((i) = 0, (sg) = (sgl); (i) < (n); (i)++, (sg) = (sg)->next)
#define sg_next(sg) ((sg)->next)

struct scatterlist {
    unsigned int length;
    size_t stream_offset;
    struct scatterlist *next;
};

struct sg_table {
    struct scatterlist *sgl;
    unsigned int orig_nents;
};

struct usb_device {
    unsigned int speed;
};
struct ms912x_device {
    struct usb_device *intf;
    unsigned int bulk_pipe;
    bool use_bulk_chunks;
};

struct usb_sg_request {
    int status;
    size_t bytes;
};

struct ms912x_usb_request {
    struct ms912x_device *ms912x;
    struct usb_sg_request sgr;
    struct sg_table transfer_sgt;
    size_t transfer_len;
    size_t transfer_capacity;
    size_t transferred;
    int timer;
};

static bool use_bulk_chunks = true;

struct chunk {
    size_t bytes;
    unsigned int nents;
    size_t missing_bytes;
    unsigned int elapsed_ms;
    int init_error;
    int transport_status;
};

static unsigned long jiffies, deadline;
static const struct chunk *chunks;
static unsigned int chunk_count, submitted;
static size_t mapped_bytes;

static struct usb_device *interface_to_usbdev(struct usb_device *usb)
{
    return usb;
}

static int usb_sg_init(struct usb_sg_request *sgr, struct usb_device *usb,
                       unsigned int pipe, unsigned int period,
                       struct scatterlist *sg, int nents, size_t length,
                       unsigned int flags)
{
    assert(usb && pipe && period == 0 && flags == GFP_KERNEL);
    assert(submitted < chunk_count);
    const struct chunk *chunk = &chunks[submitted++];
    assert(length == chunk->bytes && (unsigned int)nents == chunk->nents);
    size_t bytes = 0;
    for (int i = 0; i < nents; i++, sg = sg->next) {
        assert(sg && sg->stream_offset == mapped_bytes + bytes);
        assert(sg->length > 0);
        if (i < nents - 1)
            assert(sg->length % 512 == 0);
        bytes += sg->length;
    }
    assert(bytes == length);
    mapped_bytes += bytes;
    sgr->status = chunk->transport_status;
    sgr->bytes = length - chunk->missing_bytes;
    return chunk->init_error;
}

static void mod_timer(int *timer, unsigned long expires)
{
    assert(!chunks[submitted - 1].init_error && !*timer);
    assert(expires == deadline);
    *timer = 1;
}

static void usb_sg_wait(struct usb_sg_request *sgr)
{
    assert(sgr && !chunks[submitted - 1].init_error);
    jiffies += chunks[submitted - 1].elapsed_ms;
}

static int timer_delete_sync(int *timer)
{
    assert(*timer);
    *timer = 0;
    return !time_after_eq(jiffies, deadline);
}

#include "send_request.inc"

static void check(unsigned int speed, size_t len, int expected,
                  size_t expected_progress, const unsigned int *original_lengths,
                  unsigned int count, const struct chunk *expected_chunks,
                  unsigned int expected_chunk_count)
{
    struct scatterlist *sg = calloc(count, sizeof(*sg));
    assert(sg);
    struct usb_device usb = { .speed = speed };
    struct ms912x_device dev = {
        .intf = &usb,
        .bulk_pipe = 4,
        .use_bulk_chunks = use_bulk_chunks,
    };
    struct ms912x_usb_request request = {
        .ms912x = &dev,
        .transfer_sgt = { .sgl = sg, .orig_nents = count },
        .transfer_len = len,
        .transferred = 17,
    };

    for (unsigned int i = 0; i < count; i++) {
        sg[i].length = original_lengths[i];
        sg[i].stream_offset = request.transfer_capacity;
        sg[i].next = i + 1 < count ? &sg[i + 1] : NULL;
        request.transfer_capacity += sg[i].length;
    }

    submitted = 0;
    mapped_bytes = 0;
    chunks = expected_chunks;
    chunk_count = expected_chunk_count;
    jiffies = 100;
    deadline = jiffies + msecs_to_jiffies(5000);
    assert(ms912x_send_request(&request) == expected);
    assert(submitted == chunk_count);
    assert(request.transferred == expected_progress);
    assert(!request.timer);
    for (unsigned int i = 0; i < count; i++)
        assert(sg[i].length == original_lengths[i]);

    free(sg);
}

static void check_short_requests(void)
{
    const unsigned int lengths[] = { 8192, 4096, 16384, 500 };
    const unsigned int len = 10001, count = ARRAY_SIZE(lengths);
    const unsigned int sum = 8192 + 4096 + 16384 + 500;

    check(USB_SPEED_HIGH, 0, -EINVAL, 0, lengths, count, NULL, 0);
    check(USB_SPEED_HIGH, sum + 1, -EINVAL, 0, lengths, count, NULL, 0);

    for (unsigned int i = 1; i <= sum; i++) {
        unsigned int nents = i <= 8192 ? 1 : i <= 12288 ? 2 : i <= 28672 ? 3 : 4;
        struct chunk chunk = { .bytes = i, .nents = nents };

        check(USB_SPEED_HIGH, i, 0, i, lengths, count, &chunk, 1);
    }

    const struct chunk failure = { .bytes = len, .nents = 2, .init_error = -ENOMEM };
    check(USB_SPEED_HIGH, len, -ENOMEM, 0, lengths, count, &failure, 1);
    const struct chunk short_write = { .bytes = len, .nents = 2, .missing_bytes = 1 };
    check(USB_SPEED_HIGH, len, -EIO, len - 1, lengths, count, &short_write, 1);
    const struct chunk disconnected = {
        .bytes = len, .nents = 2, .missing_bytes = len, .transport_status = -ENODEV,
    };
    check(USB_SPEED_HIGH, len, -ENODEV, 0, lengths, count, &disconnected, 1);
}

static void check_chunk_boundaries(void)
{
    const unsigned int page = 4096;
    const unsigned int len = 1920 * 1080 * 2 + 16;
    const unsigned int fragments = (len + page - 1) / page;
    const unsigned int frame_chunks = (len + SZ_64K - 1) / SZ_64K;
    unsigned int fragment_lengths[fragments];
    struct chunk expected[frame_chunks];
    unsigned int remaining = len;

    for (unsigned int i = 0; i < fragments; i++)
        fragment_lengths[i] = min_t(unsigned int, page, len - i * page);
    for (unsigned int i = 0; i < frame_chunks; i++) {
        unsigned int bytes = min_t(unsigned int, remaining, SZ_64K);

        expected[i] = (struct chunk){ .bytes = bytes, .nents = (bytes + page - 1) / page };
        remaining -= bytes;
    }

    check(USB_SPEED_HIGH, len, 0, len, fragment_lengths, fragments, expected, frame_chunks);
    const struct chunk single = { .bytes = len, .nents = fragments };
    check(USB_SPEED_SUPER, len, 0, len, fragment_lengths, fragments, &single, 1);
    use_bulk_chunks = false;
    check(USB_SPEED_HIGH, len, 0, len, fragment_lengths, fragments, &single, 1);
    use_bulk_chunks = true;

    /* A coalesced entry can occupy a whole chunk. Keep later entries intact. */
    const unsigned int coalesced[] = { SZ_64K, 49152, 16384, SZ_64K };
    const struct chunk packed[] = {
        { .bytes = SZ_64K, .nents = 1 },
        { .bytes = SZ_64K, .nents = 2 },
        { .bytes = 1234, .nents = 1 },
    };
    const size_t packed_len = 2 * SZ_64K + 1234;
    check(USB_SPEED_HIGH, packed_len, 0, packed_len, coalesced, ARRAY_SIZE(coalesced),
          packed, ARRAY_SIZE(packed));

    /* The available remainder of a chunk cannot split a coalesced entry. */
    const unsigned int uneven[] = { 49152, 32768, 32768, 8192 };
    const struct chunk rounded[] = {
        { .bytes = 49152, .nents = 1 },
        { .bytes = SZ_64K, .nents = 2 },
        { .bytes = 1234, .nents = 1 },
    };
    const size_t rounded_len = 49152 + SZ_64K + 1234;
    check(USB_SPEED_HIGH, rounded_len, 0, rounded_len, uneven, ARRAY_SIZE(uneven),
          rounded, ARRAY_SIZE(rounded));
}

static void check_deadline(void)
{
    const unsigned int lengths[] = { SZ_64K, SZ_64K, SZ_64K };
    const size_t len = 2 * SZ_64K + 16;
    const struct chunk interrupted[] = {
        { .bytes = SZ_64K, .nents = 1, .elapsed_ms = 4999 },
        { .bytes = SZ_64K, .nents = 1, .elapsed_ms = 1, .missing_bytes = SZ_64K - 512,
          .transport_status = -ECONNRESET },
    };
    check(USB_SPEED_HIGH, len, -ETIMEDOUT, SZ_64K + 512, lengths, ARRAY_SIZE(lengths),
          interrupted, ARRAY_SIZE(interrupted));

    /* A successful but late intermediate chunk leaves no time for the rest. */
    const struct chunk expired = { .bytes = SZ_64K, .nents = 1, .elapsed_ms = 5000 };
    check(USB_SPEED_HIGH, len, -ETIMEDOUT, SZ_64K, lengths, ARRAY_SIZE(lengths), &expired, 1);

    /* A successful final chunk still wins if cancellation had nothing to do. */
    check(USB_SPEED_HIGH, SZ_64K, 0, SZ_64K, lengths, ARRAY_SIZE(lengths), &expired, 1);

    const struct chunk regular_cancel = {
        .bytes = SZ_64K, .nents = 1, .missing_bytes = SZ_64K, .transport_status = -ECONNRESET,
    };
    check(USB_SPEED_HIGH, len, -ECONNRESET, 0, lengths, ARRAY_SIZE(lengths), &regular_cancel, 1);
}

int main(void)
{
    check_short_requests();
    check_chunk_boundaries();
    check_deadline();
    puts("All request-prefix, packet-boundary and error restoration checks passed.");
    return 0;
}
