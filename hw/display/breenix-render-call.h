/* SPDX-License-Identifier: MIT */
#ifndef BREENIX_RENDER_CALL_H
#define BREENIX_RENDER_CALL_H
#include <epoxy/egl.h>
void breenix_renderer_invoke(void (*fn)(void *), void *arg);

/*
 * A fence that the GPU itself reports: when all that the current context has
 * been asked to draw is done, done(opaque, fence) runs on a thread of its own.
 * The caller sends the drawing off (glFlush), at once or with more behind it.
 * The calls come in the order of the fences; one can stand for the fences
 * before it too. False if there is no such fence to be had.
 */
bool breenix_fence(EGLDisplay display, void *metal_device,
                   void (*done)(void *opaque, uint64_t fence), void *opaque,
                   uint64_t fence);
/* No call comes any more for the fences up to now. */
void breenix_fences_forget(void);
#endif
