# Another GNOME version for try_in_shell.py. Used by try_in_containers.sh.
ARG RELEASE
FROM ubuntu:$RELEASE
# Ubuntu moves releases without support to another server.
RUN apt-get update || { \
        sed -i -E 's#//(archive|security)\.ubuntu\.com#//old-releases.ubuntu.com#' \
            /etc/apt/sources.list.d/ubuntu.sources && apt-get update; }
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        dbus dbus-user-session dconf-gsettings-backend fonts-ubuntu gir1.2-gtk-4.0 gjs \
        gnome-shell gnome-shell-ubuntu-extensions libgl1-mesa-dri python3 python3-gi \
        ubuntu-session yaru-theme-gnome-shell || \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        dbus dbus-user-session dconf-gsettings-backend fonts-ubuntu gir1.2-gtk-4.0 gjs \
        gnome-shell libgl1-mesa-dri python3 python3-gi ubuntu-session \
        yaru-theme-gnome-shell
RUN useradd --create-home tester
USER tester
