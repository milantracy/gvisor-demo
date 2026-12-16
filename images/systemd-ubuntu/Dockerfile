# From gVisor's images/systemd-user/systemd-ubuntu (Apache 2.0). See
# https://gvisor.dev/blog/2026/09/17/systemd-in-gvisor/
FROM ubuntu:26.04

# Tell systemd it is running inside a container.
ENV container=docker
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get install -y \
    systemd systemd-sysv dbus dbus-user-session libpam-systemd sudo curl && \
    apt-get clean

# Mask the services that do not work in gVisor.
RUN ln -s /dev/null /etc/systemd/system/systemd-sysctl.service && \
    ln -s /dev/null /etc/systemd/system/e2scrub_reap.service && \
    ln -s /dev/null /etc/systemd/system/getty@tty1.service && \
    ln -s /dev/null /etc/systemd/system/systemd-resolved.service

CMD ["/sbin/init"]
