/*
 * Stops the main thread of the QEMU it is loaded into between drawing its
 * window and the moment macOS reads what was drawn.
 *
 * test_cocoa_memory.py inserts this library into the real executable.  AppKit
 * records what drawRect: draws, and reads the pixels when the window's
 * transaction is committed, after drawRect: has returned.  While the file
 * "hold" exists in the directory COCOA_MEMORY_DIR, a drawRect: that has drawn
 * says "drawn", and returns only when the file is gone.
 *
 * It also keeps the first cursor image that the window gives to its layer, and
 * says "cursor", its number, and the first pixel of the kept image, at each one.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>

static bool present(const char *name)
{
    char path[1024];

    snprintf(path, sizeof(path), "%s/%s", getenv("COCOA_MEMORY_DIR"), name);
    return access(path, F_OK) == 0;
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
    Method method = class_getInstanceMethod(objc_getClass(class_name),
                                            sel_registerName(selector));

    if (!method) {
        fprintf(stderr, "driver: no -[%s %s]\n", class_name, selector);
        _exit(2);
    }
    return method_setImplementation(method, imp_implementationWithBlock(block));
}

static void say_first_pixel(CGImageRef image)
{
    static int number;
    CFDataRef data = CGDataProviderCopyData(CGImageGetDataProvider(image));

    fprintf(stderr, "cursor %d %08x\n", ++number,
            *(const uint32_t *)CFDataGetBytePtr(data));
    CFRelease(data);
}

__attribute__((constructor)) static void install(void)
{
    __block IMP draw_rect, set_cursor;

    setlinebuf(stderr);
    ((NSMutableDictionary *)[[NSBundle mainBundle] infoDictionary])[@"LSUIElement"] = @"1";

    /* On screen, as AppKit draws no other window, and out of the user's way. */
    replace("NSWindow", "makeKeyAndOrderFront:", ^(NSWindow *self, id sender) {
        self.ignoresMouseEvents = YES;
        [self orderBack:nil];
    });
    draw_rect = replace("QemuCocoaView", "drawRect:", ^(NSView *self, NSRect rect) {
        ((void (*)(id, SEL, NSRect))draw_rect)(self, @selector(drawRect:), rect);
        if (present("hold")) {
            fprintf(stderr, "drawn\n");
            while (present("hold")) {
                usleep(1000);
            }
        }
    });
    set_cursor = replace("QemuCocoaView", "setCursor:", ^(id self, void *cursor) {
        static CGImageRef first;
        CALayer *layer;

        ((void (*)(id, SEL, void *))set_cursor)(self, sel_registerName("setCursor:"), cursor);
        layer = [self valueForKey:@"cursorLayer"];
        if (!first && layer.contents) {
            first = CGImageRetain((CGImageRef)layer.contents);
        }
        if (first) {
            say_first_pixel(first);
        }
    });
}
