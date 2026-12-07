/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef MS912X_COMPAT_H
#define MS912X_COMPAT_H

#include <linux/version.h>

#if __has_include(<drm/drm_fbdev_shmem.h>)
#include <drm/drm_fbdev_shmem.h>
#else
#include <drm/drm_fbdev_generic.h>
#endif

/* Some stable kernels backport the client header without the shmem hooks. */
#if defined(DRM_FBDEV_SHMEM_DRIVER_OPS) && __has_include(<drm/clients/drm_client_setup.h>)
#include <drm/clients/drm_client_setup.h>
#define MS912X_DRM_CLIENT_SETUP
#elif defined(DRM_FBDEV_SHMEM_DRIVER_OPS) && __has_include(<drm/drm_client_setup.h>)
#include <drm/drm_client_setup.h>
#define MS912X_DRM_CLIENT_SETUP
#endif

static inline void ms912x_fbdev_setup(struct drm_device *dev)
{
#ifdef MS912X_DRM_CLIENT_SETUP
	drm_client_setup(dev, NULL);
#elif __has_include(<drm/drm_fbdev_shmem.h>)
	drm_fbdev_shmem_setup(dev, 0);
#else
	drm_fbdev_generic_setup(dev, 0);
#endif
}

/* Linux 6.16 added a DMA device override to the DRM core. */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 16, 0)
#define MS912X_DRM_CORE_DMA_DEV
#endif

/* Linux 7.2 renamed the state carried by atomic modesetting callbacks. */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 2, 0)
#define ms912x_atomic_state drm_atomic_commit
#else
#define ms912x_atomic_state drm_atomic_state
#endif

#endif
