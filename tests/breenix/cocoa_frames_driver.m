/*
 * Makes the display of the QEMU it is loaded into slow, and watches its main
 * thread.
 *
 * test_cocoa_frames.py inserts this library into the real executable.  Every
 * wait for a drawable takes a fixed time, as on a display whose refreshes are
 * all taken.  The main thread is asked for an answer all the time, as events
 * would ask it.  The window is never put on screen.
 *
 * Files in the directory COCOA_FRAMES_DIR change more while they exist:
 *   dark     the display has no drawable to give
 *   fail     the GPU fails every copy that is to be presented
 *   console  the window shows the console with this index
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#import <Cocoa/Cocoa.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include <time.h>

#define DRAWABLE_WAIT_US 30000

@interface NSObject (QemuCocoaAppController)
- (void)displayConsole:(id)sender;
@end

/* The Python side reads the same clock. */
static double now(void)
{
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1e9;
}

static NSString *file(NSString *name)
{
    NSString *directory = NSProcessInfo.processInfo.environment[@"COCOA_FRAMES_DIR"];

    return [directory stringByAppendingPathComponent:name];
}

static bool present(NSString *name)
{
    return [NSFileManager.defaultManager fileExistsAtPath:file(name)];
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

static void replace_command_buffer(void)
{
    static char failed;
    __block IMP present_drawable, status;
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    const char *name = object_getClassName([[device newCommandQueue] commandBuffer]);

    present_drawable = replace(name, "presentDrawable:", ^(id self, id drawable) {
        bool fail = present(@"fail");

        if (fail) {
            objc_setAssociatedObject(self, &failed, @YES, OBJC_ASSOCIATION_RETAIN);
        }
        fprintf(stderr, "copy %s\n", fail ? "failed" : "good");
        ((void (*)(id, SEL, id))present_drawable)(self, @selector(presentDrawable:), drawable);
    });
    status = replace(name, "status", ^MTLCommandBufferStatus(id self) {
        if (objc_getAssociatedObject(self, &failed)) {
            return MTLCommandBufferStatusError;
        }
        return ((MTLCommandBufferStatus (*)(id, SEL))status)(self, @selector(status));
    });
}

static void show_console(void)
{
    static int shown;
    NSString *index = [NSString stringWithContentsOfFile:file(@"console")
                                                encoding:NSUTF8StringEncoding error:NULL];

    if (index.length && index.intValue != shown) {
        NSMenuItem *item = [[NSMenuItem alloc] init];

        item.tag = shown = index.intValue;
        dispatch_async(dispatch_get_main_queue(), ^{
            [(NSObject *)NSApp.delegate displayConsole:item];
        });
    }
}

__attribute__((constructor)) static void install(void)
{
    __block IMP next_drawable;

    setlinebuf(stderr);
    ((NSMutableDictionary *)[[NSBundle mainBundle] infoDictionary])[@"LSUIElement"] = @"1";
    replace("NSWindow", "makeKeyAndOrderFront:", ^(id self, id sender) {});
    replace_command_buffer();
    next_drawable = replace("CAMetalLayer", "nextDrawable", ^id(id self) {
        double asked = now();
        id drawable = nil;

        usleep(DRAWABLE_WAIT_US);
        if (!present(@"dark")) {
            drawable = ((id (*)(id, SEL))next_drawable)(self, @selector(nextDrawable));
        }
        fprintf(stderr, "%s %s %.6f %.6f\n", drawable ? "drawable" : "nothing",
                [NSThread isMainThread] ? "main" : "other", asked, now());
        return drawable;
    });

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0), ^{
        for (;;) {
            double asked = now();

            dispatch_async(dispatch_get_main_queue(), ^{
                fprintf(stderr, "answer %.6f %.6f\n", asked, now());
            });
            @autoreleasepool {
                show_console();
            }
            usleep(5000);
        }
    });
}
