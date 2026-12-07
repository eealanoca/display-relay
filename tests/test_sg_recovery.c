// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>

#define container_of(pointer, type, member) \
    ((type *) ((char *) (pointer) - offsetof(type, member)))

struct work_struct {};
struct usb_device {};
struct drm_device {};

struct ms912x_device {
    struct drm_device drm;
    struct usb_device *intf;
    unsigned int bulk_pipe;
    bool stream_dirty;
    bool bulk_recovery_attempted;
    bool use_bulk_chunks;
    int needs_full_refresh;
};

struct ms912x_usb_request {
    struct ms912x_device *ms912x;
    struct work_struct work;
    bool full_refresh;
    size_t transfer_len;
    size_t transferred;
    unsigned int done;
};

enum usb_event { SEND, CLEAR_HALT };

struct fixture {
    struct usb_device usb;
    struct ms912x_device device;
    struct ms912x_usb_request request;
    bool device_present;
    bool entered;
    int send_results[2];
    size_t sends;
    int clear_result;
    enum usb_event events[3];
    size_t event_count;
};

static struct fixture fixture;

static void record_event(enum usb_event event)
{
    assert(fixture.entered);
    assert(fixture.event_count < sizeof(fixture.events) / sizeof(fixture.events[0]));
    fixture.events[fixture.event_count++] = event;
}

static struct usb_device *interface_to_usbdev(struct usb_device *usb)
{
    assert(usb == &fixture.usb);
    return usb;
}

static bool drm_dev_enter(struct drm_device *drm, int *idx)
{
    assert(drm == &fixture.device.drm);
    assert(!fixture.entered);
    *idx = 1;
    fixture.entered = fixture.device_present;
    return fixture.entered;
}

static void drm_dev_exit(int idx)
{
    assert(idx == 1 && fixture.entered);
    fixture.entered = false;
}

static void complete(unsigned int *done)
{
    assert(done == &fixture.request.done && *done == 0);
    assert(!fixture.entered);
    ++*done;
}

static void atomic_set(int *target, int value)
{
    assert(target == &fixture.device.needs_full_refresh);
    *target = value;
}

static int ms912x_send_request(struct ms912x_usb_request *request)
{
    assert(request == &fixture.request);
    record_event(SEND);
    assert(fixture.sends < sizeof(fixture.send_results) / sizeof(fixture.send_results[0]));
    int ret = fixture.send_results[fixture.sends++];
    request->transferred = ret ? 0 : request->transfer_len;
    return ret;
}

static int usb_clear_halt(struct usb_device *usb, unsigned int pipe)
{
    assert(usb == &fixture.usb && pipe == 4);
    record_event(CLEAR_HALT);
    return fixture.clear_result;
}

#define drm_err_ratelimited(...) ((void) 0)
#define drm_warn_ratelimited(...) ((void) 0)

#include "request_work.inc"

static void reset_fixture(void)
{
    memset(&fixture, 0, sizeof(fixture));
    fixture.device.intf = &fixture.usb;
    fixture.device.bulk_pipe = 4;
    fixture.request.ms912x = &fixture.device;
    fixture.request.transfer_len = 8192;
    fixture.device_present = true;
}

static void run_request(bool full_refresh, int send_result, int retry_result)
{
    fixture.request.full_refresh = full_refresh;
    fixture.request.done = 0;
    fixture.send_results[0] = send_result;
    fixture.send_results[1] = retry_result;
    fixture.event_count = fixture.sends = 0;
    ms912x_request_work(&fixture.request.work);
    assert(fixture.request.done == 1);
}

static void test_full_frame_retry(void)
{
    reset_fixture();
    run_request(true, -ETIMEDOUT, 0);
    assert(fixture.event_count == 3);
    assert(fixture.events[0] == SEND && fixture.events[1] == CLEAR_HALT &&
           fixture.events[2] == SEND);
    assert(!fixture.device.stream_dirty && !fixture.device.bulk_recovery_attempted);
    assert(fixture.device.use_bulk_chunks);
}

static void test_skip_stale_partial_updates(void)
{
    reset_fixture();
    run_request(false, -EPIPE, -EIO);
    assert(fixture.event_count == 2);
    assert(fixture.events[0] == SEND && fixture.events[1] == CLEAR_HALT);
    assert(fixture.device.stream_dirty && fixture.device.bulk_recovery_attempted);
    assert(!fixture.device.use_bulk_chunks);
    assert(fixture.device.needs_full_refresh == 1);

    fixture.device.needs_full_refresh = 0;
    run_request(false, -EIO, -EIO);
    assert(fixture.event_count == 0);
    assert(fixture.device.needs_full_refresh == 1);

    fixture.device.needs_full_refresh = 0;
    run_request(true, 0, -EIO);
    assert(fixture.event_count == 1 && fixture.events[0] == SEND);
    assert(!fixture.device.stream_dirty && !fixture.device.bulk_recovery_attempted);
}

static void test_limit_recovery_attempts(void)
{
    reset_fixture();
    run_request(true, -ETIMEDOUT, -ETIMEDOUT);
    assert(fixture.event_count == 3);
    assert(fixture.device.stream_dirty && fixture.device.bulk_recovery_attempted);
    assert(fixture.device.needs_full_refresh == 1);

    run_request(true, -ETIMEDOUT, -ETIMEDOUT);
    assert(fixture.event_count == 1 && fixture.events[0] == SEND);
    assert(fixture.device.stream_dirty && fixture.device.bulk_recovery_attempted);
}

static void test_failed_clear_does_not_retry(void)
{
    reset_fixture();
    fixture.clear_result = -EIO;
    run_request(true, -EPIPE, -EIO);
    assert(fixture.event_count == 2);
    assert(fixture.events[0] == SEND && fixture.events[1] == CLEAR_HALT);
    assert(fixture.device.needs_full_refresh == 1);
}

static void test_no_recovery_on_disconnect(void)
{
    reset_fixture();
    fixture.device_present = false;
    run_request(true, 0, 0);
    assert(fixture.event_count == 0);

    fixture.device_present = true;
    run_request(true, -ENODEV, 0);
    assert(fixture.event_count == 1 && fixture.events[0] == SEND);
    run_request(true, -ESHUTDOWN, 0);
    assert(fixture.event_count == 1 && fixture.events[0] == SEND);
    assert(!fixture.device.stream_dirty && fixture.device.needs_full_refresh == 0);
}

int main(void)
{
    test_full_frame_retry();
    test_skip_stale_partial_updates();
    test_limit_recovery_attempts();
    test_failed_clear_does_not_retry();
    test_no_recovery_on_disconnect();
    return 0;
}
