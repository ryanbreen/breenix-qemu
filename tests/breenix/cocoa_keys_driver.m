/*
 * Sends key events to the Cocoa display of the QEMU it is loaded into.
 *
 * test_cocoa_command_keys.py inserts this library into the real executable,
 * so the events go through QEMU's own QemuApplication, view and menus, and
 * nowhere else: no other process and no real keyboard is involved. The window
 * is never put on screen and the process never becomes the active application.
 * Whether the window has the keyboard is therefore stated by the test, by
 * answering isKeyWindow; menu actions are recorded instead of performed.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#import <Carbon/Carbon.h>
#import <Cocoa/Cocoa.h>
#import <objc/runtime.h>

static BOOL window_is_key;
static NSWindow *guest_window;

@interface NSView (QemuCocoaView)
- (void)grabMouse;
- (void)ungrabMouse;
@end

#define INTERPOSE(new, old) \
    __attribute__((used, section("__DATA,__interpose"))) \
    static struct { const void *n, *o; } interpose_##old = \
        { (const void *)(new), (const void *)(old) }

/* No Dock icon, and no effect on the user's pointer. */
static OSStatus no_transform(const ProcessSerialNumber *psn,
                             ProcessApplicationTransformState state)
{
    return noErr;
}
INTERPOSE(no_transform, TransformProcessType);

static CGError no_associate(boolean_t connected)
{
    return kCGErrorSuccess;
}
INTERPOSE(no_associate, CGAssociateMouseAndMouseCursorPosition);

static void replace(const char *class_name, const char *selector, id block)
{
    Class class = objc_getClass(class_name);
    Method method = class_getInstanceMethod(class, sel_registerName(selector));

    if (!method) {
        fprintf(stderr, "driver: no -[%s %s]\n", class_name, selector);
        _exit(2);
    }
    class_replaceMethod(class, method_getName(method),
                        imp_implementationWithBlock(block),
                        method_getTypeEncoding(method));
}

static void record(const char *class_name, const char *selector)
{
    replace(class_name, selector, ^(id self, id sender) {
        fprintf(stderr, "host %s\n", selector);
    });
}

static void send_key(NSEventType type, NSEventModifierFlags flags,
                     NSString *characters, unsigned short key)
{
    [NSApp sendEvent:[NSEvent keyEventWithType:type
                                      location:NSZeroPoint
                                 modifierFlags:flags
                                     timestamp:0
                                  windowNumber:[guest_window windowNumber]
                                       context:nil
                                    characters:characters
                   charactersIgnoringModifiers:characters
                                     isARepeat:NO
                                       keyCode:key]];
}

static const struct {
    const char *name;
    NSEventModifierFlags flags;
    const char *characters;
    unsigned short key;
} chords[] = {
#define CMD NSEventModifierFlagCommand
#define SHIFT NSEventModifierFlagShift
#define OPT NSEventModifierFlagOption
#define CTRL NSEventModifierFlagControl
    { "cmd-z", CMD, "z", kVK_ANSI_Z },
    { "cmd-x", CMD, "x", kVK_ANSI_X },
    { "cmd-c", CMD, "c", kVK_ANSI_C },
    { "cmd-v", CMD, "v", kVK_ANSI_V },
    { "cmd-a", CMD, "a", kVK_ANSI_A },
    { "cmd-n", CMD, "n", kVK_ANSI_N },
    { "cmd-o", CMD, "o", kVK_ANSI_O },
    { "cmd-s", CMD, "s", kVK_ANSI_S },
    { "cmd-w", CMD, "w", kVK_ANSI_W },
    { "cmd-q", CMD, "q", kVK_ANSI_Q },
    { "cmd-h", CMD, "h", kVK_ANSI_H },
    { "cmd-m", CMD, "m", kVK_ANSI_M },
    { "cmd-f", CMD, "f", kVK_ANSI_F },
    { "cmd-k", CMD, "k", kVK_ANSI_K },
    { "cmd-t", CMD, "t", kVK_ANSI_T },
    { "cmd-comma", CMD, ",", kVK_ANSI_Comma },
    { "cmd-equal", CMD, "=", kVK_ANSI_Equal },
    { "cmd-minus", CMD, "-", kVK_ANSI_Minus },
    { "cmd-0", CMD, "0", kVK_ANSI_0 },
    { "cmd-backspace", CMD, "\x7f", kVK_Delete },
    { "cmd-shift-z", CMD | SHIFT, "Z", kVK_ANSI_Z },
    { "cmd-shift-s", CMD | SHIFT, "S", kVK_ANSI_S },
    { "cmd-shift-dot", CMD | SHIFT, ">", kVK_ANSI_Period },
    { "cmd-shift-slash", CMD | SHIFT, "?", kVK_ANSI_Slash },
    { "cmd-opt-h", CMD | OPT, "h", kVK_ANSI_H },
    { "cmd-ctrl-f", CMD | CTRL, "f", kVK_ANSI_F },
    { "ctrl-z", CTRL, "z", kVK_ANSI_Z },
};

static void press(NSEventModifierFlags flags, NSString *characters,
                  unsigned short key)
{
    static const struct { NSEventModifierFlags flag; unsigned short key; } mods[] = {
        { CTRL, kVK_Control }, { OPT, kVK_Option },
        { SHIFT, kVK_Shift }, { CMD, kVK_Command },
    };
    NSEventModifierFlags held = 0;

    for (int i = 0; i < 4; i++) {
        if (flags & mods[i].flag) {
            held |= mods[i].flag;
            send_key(NSEventTypeFlagsChanged, held, @"", mods[i].key);
        }
    }
    send_key(NSEventTypeKeyDown, held, characters, key);
    send_key(NSEventTypeKeyUp, held, characters, key);
    for (int i = 3; i >= 0; i--) {
        if (flags & mods[i].flag) {
            held &= ~mods[i].flag;
            send_key(NSEventTypeFlagsChanged, held, @"", mods[i].key);
        }
    }
}

static void print_menu(NSMenu *menu)
{
    for (NSMenuItem *item in [menu itemArray]) {
        NSEventModifierFlags flags = [item keyEquivalentModifierMask];

        if ([item submenu]) {
            print_menu([item submenu]);
        } else if ([item action]) {
            fprintf(stderr, "menu %s|%s%s%s%s%s\n", [[item title] UTF8String],
                    [[item keyEquivalent] length] && (flags & CTRL) ? "ctrl-" : "",
                    [[item keyEquivalent] length] && (flags & OPT) ? "opt-" : "",
                    [[item keyEquivalent] length] && (flags & SHIFT) ? "shift-" : "",
                    [[item keyEquivalent] length] && (flags & CMD) ? "cmd-" : "",
                    [[item keyEquivalent] UTF8String]);
        }
    }
}

static void run(void)
{
    static const struct { const char *name; BOOL key, inside; } states[] = {
        { "inside", YES, YES }, { "outside", YES, NO }, { "unfocused", NO, NO },
    };
    NSView *view;

    for (NSWindow *window in [NSApp windows]) {
        if ([[window contentView] isKindOfClass:objc_getClass("QemuCocoaView")]) {
            guest_window = window;
        }
    }
    view = [guest_window contentView];
    if (!view) {
        fprintf(stderr, "driver: no guest window\n");
        _exit(2);
    }
    print_menu([NSApp mainMenu]);
    for (int s = 0; s < 3; s++) {
        window_is_key = states[s].key;
        /* What the view does when the pointer enters or leaves it. */
        if (states[s].inside) {
            [view grabMouse];
        } else {
            [view ungrabMouse];
        }
        for (size_t i = 0; i < sizeof(chords) / sizeof(chords[0]); i++) {
            fprintf(stderr, "chord %s %s\n", states[s].name, chords[i].name);
            press(chords[i].flags, @(chords[i].characters), chords[i].key);
        }
    }
    fprintf(stderr, "driver: finished\n");
    _exit(0);
}

__attribute__((constructor)) static void install(void)
{
    /* Before NSApplication exists: a process without a Dock icon or menu bar. */
    ((NSMutableDictionary *)[[NSBundle mainBundle] infoDictionary])[@"LSUIElement"] = @"1";

    replace("NSWindow", "makeKeyAndOrderFront:", ^(id self, id sender) {});
    replace("NSWindow", "isKeyWindow", ^BOOL(id self) {
        return window_is_key && self == guest_window;
    });
    replace("NSApplication", "keyWindow", ^id(id self) {
        return window_is_key ? guest_window : nil;
    });
    record("NSApplication", "hide:");
    record("NSApplication", "hideOtherApplications:");
    record("NSWindow", "performMiniaturize:");

    [[NSNotificationCenter defaultCenter]
        addObserverForName:NSApplicationDidFinishLaunchingNotification
                    object:nil queue:nil usingBlock:^(NSNotification *note) {
        replace("QemuCocoaView", "hideCursor", ^(id self) {});
        replace("QemuCocoaView", "unhideCursor", ^(id self) {});
        record("QemuCocoaAppController", "doToggleFullScreen:");
        record("QemuCocoaAppController", "showQEMUDoc:");
        replace("QemuCocoaAppController", "applicationShouldTerminate:",
                ^NSApplicationTerminateReply(id self, id sender) {
            fprintf(stderr, "host terminate:\n");
            return NSTerminateCancel;
        });
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC),
                       dispatch_get_main_queue(), ^{ run(); });
    }];
}
