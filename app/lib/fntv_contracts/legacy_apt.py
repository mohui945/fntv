# coding: utf-8
"""旧 root/apt 架构遗留的软件包名单（2.7.144 起退役）。

包用户模式不安装、不卸载任何 apt 包，运行依赖全部来自 app/vendor 与
app/server/voice-assets。这里仅保留给旧代码路径/历史清理兼容使用，
不参与运行时依赖自检，也不代表当前安装流程需要这些系统包。
"""
TV_DE_PKGS = (
    "openbox", "python3-pyqt6", "python3-pyqt6.qtwebengine",
    "unclutter", "x11-xserver-utils", "xdotool", "mpv",
)
BASE_PKGS = (
    "xorg", "lightdm", "lightdm-gtk-greeter", "accountsservice",
    "dbus-x11", "dbus-user-session", "bubblewrap",
)
DE_EXTRA_PKGS = (
    "openbox", "python3-pyqt6", "python3-pyqt6.qtwebengine",
    "python3-pyqt6.qtqml", "python3-pyqt6.qtwebchannel",
    "unclutter", "x11-xserver-utils", "xdotool",
    "bubblewrap",
    "lightdm", "lightdm-gtk-greeter", "liblightdm-gobject-1-0",
)
AUDIO_PKGS = ("pulseaudio", "pavucontrol", "alsa-utils")
LEGACY_OPTIONAL_PKGS = (
    "firefox-esr", "x11vnc", "novnc", "websockify",
    "python3-websockify", "fcitx5", "fcitx5-chinese-addons",
    "fcitx5-config-qt", "fcitx5-module-wayland",
    "fcitx5-frontend-gtk2", "fcitx5-frontend-gtk3",
    "fcitx5-frontend-qt5", "libfcitx5gclient2",
)
LEGACY_DESKTOP_PKGS = (
    "xfce4", "xfce4-goodies", "fcitx5-pinyin", "fonts-wqy-microhei",
    "fonts-wqy-zenhei", "lxde", "lxde-core", "lxde-common", "lxpanel",
    "lxsession", "pcmanfm", "lxpolkit", "lxrandr", "lxscreenshot",
    "lxde-icon-theme", "lxde-settings-daemon", "lxqt-core", "lxqt-panel",
    "lxqt-session", "lxqt-config", "lxqt-sudo", "qterminal", "pcmanfm-qt",
    "plasma-workspace", "plasma-workspace-wayland", "plasma-workspace-common",
    "plasma-desktop", "kwin-x11", "kwin-common", "sddm-theme-breeze",
    "sddm-theme-debian-breeze", "xdg-desktop-portal-kde", "systemsettings",
    "kde-config-sddm", "gnome-session", "gnome-shell", "gnome-shell",
    "gnome-control-center", "mate-desktop-environment",
    "mate-desktop-environment-core", "mate-desktop-environment-extras",
    "kde-plasma-desktop", "gnome-core", "task-gnome-desktop", "gnome-colors",
    "gnome-disk-utility", "gnome-system-tools", "xfwm4", "xfdesktop4",
    "xfce4-panel", "xfce4-session", "xfce4-settings", "xfce4-terminal",
    "xfce4-notifyd", "xfce4-helpers", "xfce4-appfinder", "thunar",
    "thunar-data", "thunar-volman",
)
PURGE_PKGS = tuple(dict.fromkeys(TV_DE_PKGS + AUDIO_PKGS + DE_EXTRA_PKGS))
PURGE_FALLBACK_PKGS = tuple(dict.fromkeys(
    PURGE_PKGS + LEGACY_OPTIONAL_PKGS + LEGACY_DESKTOP_PKGS))
BUNDLE_DEBS_DIRNAME = "bundle/debs"
BUNDLE_DEBS_MANIFEST_NAME = "debs.sha256"
