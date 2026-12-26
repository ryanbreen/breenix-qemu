/*
 * Makes the display of the QEMU it is loaded into slow, and watches its main
 * thread.
 *
 * test_cocoa_frames.py inserts this library into the real executable.  Every
 * wait for a drawable takes a fixed time, as on a display whose refreshes are
 * all taken.  The main thread is asked for an answer all the time, as events
 * would ask it.  The window is never put on screen.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include <time.h>

#define DRAWABLE_WAIT_US 30000

/* The Python side reads the same clock. */
static double now(void)
{
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1e9;
}

/* No Dock icon. */
static OSStatus no_transform(const ProcessSerialNumber *psn,
                             ProcessApplicationTransformState state)
{
    return noErr;
}
__attribute__((used, section("__DATA,__interpose")))
static struct { const void *new, *old; } interpose_transform = {
    (const void *)no_transform, (const void *)TransformProcessType
};

static IMP replace(const char *class_name, const char *selector, id block)
{
    Class class = objc_getClass(class_name);
    Method method = class_getInstanceMethod(class, sel_registerName(selector));

    if (!method) {
        fprintf(stderr, "driver: no -[%s %s]\n", class_name, selector);
        _exit(2);
    }
    return method_setImplementation(method, imp_implementationWithBlock(block));
}

__attribute__((constructor)) static void install(void)
{
    __block IMP next_drawable;

    setlinebuf(stderr);
    ((NSMutableDictionary *)[[NSBundle mainBundle] infoDictionary])[@"LSUIElement"] = @"1";
    replace("NSWindow", "makeKeyAndOrderFront:", ^(id self, id sender) {});
    next_drawable = replace("CAMetalLayer", "nextDrawable", ^id(id self) {
        double asked = now();

        usleep(DRAWABLE_WAIT_US);
        id drawable = ((id (*)(id, SEL))next_drawable)(self, @selector(nextDrawable));
        fprintf(stderr, "drawable %s %.6f %.6f\n",
                [NSThread isMainThread] ? "main" : "other", asked, now());
        return drawable;
    });

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0), ^{
        for (;;) {
            double asked = now();

            dispatch_async(dispatch_get_main_queue(), ^{
                fprintf(stderr, "answer %.6f %.6f\n", asked, now());
            });
            usleep(5000);
        }
    });
}
