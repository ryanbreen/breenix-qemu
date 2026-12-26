/* SPDX-License-Identifier: MIT */
#include "qemu/osdep.h"
#include "qemu/thread.h"
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <epoxy/gl.h>
#include "breenix-render-call.h"

void breenix_renderer_invoke(void (*fn)(void *), void *arg)
{
    @autoreleasepool {
        fn(arg);
    }
}

/* Fences on their way, by number: number n uses event n % FENCES. */
#define FENCES 64
static struct {
    pthread_mutex_t lock;
    MTLSharedEventListener *listener;
    id<MTLSharedEvent> events[FENCES];
    /* Guarded by lock */
    uint64_t ids[FENCES];
    bool reached[FENCES];
    uint64_t first, next;       /* the fences from first up to next are due */
} fences = { .lock = PTHREAD_MUTEX_INITIALIZER };

static bool fences_start(id<MTLDevice> device)
{
    dispatch_queue_t queue;
    if (fences.listener) {
        return true;
    }
    for (int i = 0; i < FENCES; i++) {
        if (!fences.events[i] && !(fences.events[i] = [device newSharedEvent])) {
            return false;
        }
    }
    queue = dispatch_queue_create("org.breenix.fences",
        dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL,
                                                QOS_CLASS_USER_INTERACTIVE, 0));
    fences.listener = [[MTLSharedEventListener alloc] initWithDispatchQueue:queue];
    dispatch_release(queue);
    return fences.listener != nil;
}

bool breenix_fence(EGLDisplay display, void *metal_device,
                   void (*done)(void *opaque, uint64_t fence), void *opaque,
                   uint64_t fence)
{
    uint64_t number, value;
    EGLSync sync;
    int slot;

    if (!metal_device || !fences_start((__bridge id<MTLDevice>)metal_device)) {
        return false;
    }
    /* Only this thread, the renderer, adds one. */
    pthread_mutex_lock(&fences.lock);
    number = fences.next;
    if (number - fences.first == FENCES) {
        pthread_mutex_unlock(&fences.lock);
        return false;
    }
    slot = number % FENCES;
    value = number / FENCES + 1;
    pthread_mutex_unlock(&fences.lock);

    EGLAttrib attribs[] = {
        EGL_SYNC_METAL_SHARED_EVENT_OBJECT_ANGLE, (EGLAttrib)fences.events[slot],
        EGL_SYNC_METAL_SHARED_EVENT_SIGNAL_VALUE_LO_ANGLE, value & UINT32_MAX,
        EGL_SYNC_METAL_SHARED_EVENT_SIGNAL_VALUE_HI_ANGLE, value >> 32,
        EGL_NONE
    };
    sync = eglCreateSync(display, EGL_SYNC_METAL_SHARED_EVENT_ANGLE, attribs);
    if (sync == EGL_NO_SYNC) {
        return false;
    }
    eglDestroySync(display, sync);

    pthread_mutex_lock(&fences.lock);
    fences.ids[slot] = fence;
    fences.reached[slot] = false;
    fences.next++;
    pthread_mutex_unlock(&fences.lock);
    [fences.events[slot] notifyListener:fences.listener atValue:value
                                  block:^(id<MTLSharedEvent> event, uint64_t at) {
        pthread_mutex_lock(&fences.lock);
        if (number >= fences.first) {
            uint64_t last = fences.first;
            fences.reached[slot] = true;
            while (fences.first < fences.next && fences.reached[fences.first % FENCES]) {
                fences.first++;
            }
            if (fences.first > last) {
                done(opaque, fences.ids[(fences.first - 1) % FENCES]);
            }
        }
        pthread_mutex_unlock(&fences.lock);
    }];
    return true;
}

void breenix_fences_forget(void)
{
    pthread_mutex_lock(&fences.lock);
    fences.first = fences.next;
    pthread_mutex_unlock(&fences.lock);
}
