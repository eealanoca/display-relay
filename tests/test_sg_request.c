// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>

#define GFP_KERNEL 0
#define jiffies 0
#define msecs_to_jiffies(ms) (ms)
#define for_each_sg(sgl, sg, n, i) \
    for ((i) = 0, (sg) = (sgl); (i) < (n); (i)++, (sg) = (sg)->next)

struct scatterlist {
    unsigned int length;
    struct scatterlist *next;
};

struct sg_table {
    struct scatterlist *sgl;
    unsigned int orig_nents;
};

struct usb_device {};
struct ms912x_device {
    struct usb_device *intf;
    unsigned int bulk_pipe;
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
    int timer;
};

static int init_error, transport_status;
static bool timeout, short_write;
static unsigned int mapped_nents;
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
    mapped_nents = nents;
    for (int i = 0; i < nents; i++, sg = sg->next) {
        assert(sg->length > 0);
        if (i < nents - 1)
            assert(sg->length % 512 == 0);
        mapped_bytes += sg->length;
    }
    assert(mapped_bytes == length);
    sgr->status = transport_status;
    sgr->bytes = short_write ? length - 1 : length;
    return init_error;
}

static void mod_timer(int *timer, unsigned int expires)
{
    assert(!init_error && !*timer && expires == 5000);
    *timer = 1;
}

static void usb_sg_wait(struct usb_sg_request *sgr)
{
    assert(!init_error && sgr->bytes > 0);
}

static int timer_delete_sync(int *timer)
{
    assert(*timer);
    *timer = 0;
    return !timeout;
}

#include "send_request.inc"

static void check(size_t len, int expected, unsigned int expected_nents,
                  const unsigned int *original_lengths, unsigned int count)
{
    struct scatterlist *sg = calloc(count, sizeof(*sg));
    assert(sg);
    struct usb_device usb;
    struct ms912x_device dev = { &usb, 4 };
    struct ms912x_usb_request request = {
        .ms912x = &dev,
        .transfer_sgt = { .sgl = sg, .orig_nents = count },
        .transfer_len = len,
    };

    for (unsigned int i = 0; i < count; i++) {
        sg[i].length = original_lengths[i];
        sg[i].next = i + 1 < count ? &sg[i + 1] : NULL;
    }

    mapped_nents = 0;
    mapped_bytes = 0;
    assert(ms912x_send_request(&request) == expected);
    assert(mapped_nents == expected_nents);
    assert(mapped_bytes == (expected_nents ? len : 0));
    assert(!request.timer);
    for (unsigned int i = 0; i < count; i++)
        assert(sg[i].length == original_lengths[i]);

    free(sg);
}

int main(void)
{
    const unsigned int lengths[] = { 8192, 4096, 16384, 500 };
    const unsigned int len = 10001, count = sizeof(lengths)/sizeof(lengths[0]);
    unsigned int sum = 0;

    for (unsigned int i = 0; i < count; i++)
        sum += lengths[i];

    check(0, -EINVAL, 0, lengths, count);
    check(sum + 1, -EINVAL, 0, lengths, count);

    for (unsigned int i = 1; i <= sum; i++) {
        unsigned int nents = i <= 8192 ? 1 : i <= 12288 ? 2 : i <= 28672 ? 3 : 4;
        check(i, 0, nents, lengths, count);
    }

    init_error = -ENOMEM;
    check(len, -ENOMEM, 2, lengths, count);
    init_error = 0;
    timeout = true;
    check(len, -ETIMEDOUT, 2, lengths, count);
    timeout = false;
    short_write = true;
    check(len, -EIO, 2, lengths, count);
    short_write = false;
    transport_status = -ENODEV;
    check(len, -ENODEV, 2, lengths, count);
    transport_status = 0;

    const unsigned int capacity = 1920 * 1200 * 2 + 16, page = 4096;
    const unsigned int fragments = (capacity + page - 1) / page;
    unsigned int *fragment_lengths = calloc(fragments, sizeof(*fragment_lengths));
    assert(fragment_lengths);
    for (unsigned int i = 0; i < fragments - 1; i++)
        fragment_lengths[i] = page;
    fragment_lengths[fragments - 1] = capacity - (fragments - 1) * page;
    check(capacity, 0, fragments, fragment_lengths, fragments);
    const unsigned int sizes[] = {24, 64 * 32 * 2 + 16, 200 * 80 * 2 + 16, 1920 * 1080 * 2 + 16};
    for (unsigned int i = 0; i < sizeof(sizes)/sizeof(sizes[0]); i++) {
        const unsigned int entries = (sizes[i] + page - 1) / page;
        check(sizes[i], 0, entries, fragment_lengths, fragments);
        printf("Payload %u bytes: %u of %u 4 KiB map entries, %u of %u bytes mapped\n",
               sizes[i], entries, fragments, sizes[i], capacity);
    }
    free(fragment_lengths);
    puts("All request-prefix, packet-boundary and error restoration checks passed.");
    return 0;
}
