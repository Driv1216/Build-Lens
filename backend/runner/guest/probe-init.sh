#!/bin/sh
# Trusted init for the supervisor feasibility fixture.
set -eu
export PATH=/sbin:/bin:/usr/sbin:/usr/bin

/bin/busybox mount -t proc -o hidepid=2 proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t cgroup2 -o nosuid,nodev,noexec cgroup2 /sys/fs/cgroup
/bin/busybox mount -t devtmpfs devtmpfs /dev
/bin/busybox mount -t tmpfs -o nosuid,nodev tmpfs /run
modprobe virtio_blk
modprobe squashfs
modprobe virtio_rng

for attempt in 1 2 3 4 5; do
    if [ -b /dev/vda ]; then
        break
    fi
    /bin/busybox sleep 1
done

/bin/busybox mkdir /modules-disk
/bin/busybox mount -t squashfs -o ro,nosuid,nodev /dev/vda /modules-disk
/bin/busybox mount --bind /modules-disk/modules /lib/modules
modprobe vmw_vsock_virtio_transport
/bin/busybox ip link set lo up

if [ -d /provision/packages ]; then
    /bin/busybox mkdir -p /run/buildlens-workload
    /bin/busybox chmod 755 /run/buildlens-workload
    # Only signed Alpine platform artifacts enter this image-building step.
    # Repository package installations remain unprivileged workloads.
    /usr/sbin/apk --root /run/buildlens-workload --keys-dir /etc/apk/keys \
        --initdb --no-network --no-cache --no-scripts --force-non-repository --no-progress \
        add /provision/packages/*.apk
fi

if [ -d /provision/inputs ]; then
    /bin/busybox cp -R /provision/inputs /run/buildlens-workload/fixtures
fi

exec /buildlens-supervisor
