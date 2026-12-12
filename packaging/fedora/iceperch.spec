# Fedora package (COPR). Same rules as the .deb (V2-PLAN M3): no questions, never touches other apps'
# files, nothing left after removal. Built from a release tarball of the repository.
Name:           iceperch
Version:        0.2.0
Release:        1%{?dist}
Summary:        iPhone as a webcam: the computer side
License:        MIT
URL:            https://iceperch.com/
Source0:        https://github.com/Bg983HjPD992/iceperch/archive/v%{version}/iceperch-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  systemd-rpm-macros

Requires:       python3 >= 3.10
Requires:       python3-gobject
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Requires:       gstreamer1-plugins-bad-free
# Software H.264 decoding: Cisco's OpenH264 (enabled by default on Fedora) or FFmpeg's (RPM Fusion).
Requires:       (gstreamer1-plugin-openh264 or gstreamer1-plugin-libav)
Requires:       usbmuxd
Requires:       kmod
Requires:       util-linux
Recommends:     libnotify
# The virtual camera's kernel module is in RPM Fusion; `iceperch doctor` explains when it is missing.
Recommends:     akmod-v4l2loopback
%{?systemd_requires}

%description
Iceperch turns an iPhone into a webcam over USB. This package provides the
"iPhone Camera" virtual camera (a v4l2loopback device) and a small service
that starts at login for each user, receives the video from the Iceperch app
on the phone, decodes it and keeps the camera producing frames, with a
placeholder picture while no phone is connected.

%prep
%autosetup -n iceperch-%{version}

%build

%install
P=linux/install/package
install -Dm755 $P/usr/bin/iceperch %{buildroot}%{_bindir}/iceperch
install -Dm755 $P/usr/lib/iceperch/package-helper %{buildroot}%{_prefix}/lib/iceperch/package-helper
install -d %{buildroot}%{_prefix}/lib/iceperch/iceperch
install -m644 linux/iceperch/*.py linux/iceperch/placeholder.png %{buildroot}%{_prefix}/lib/iceperch/iceperch/
install -Dm644 $P/usr/lib/modprobe.d/iceperch.conf %{buildroot}%{_modprobedir}/iceperch.conf
install -Dm644 $P/usr/lib/modules-load.d/iceperch.conf %{buildroot}%{_modulesloaddir}/iceperch.conf
install -Dm644 debian/iceperch.user.service %{buildroot}%{_userunitdir}/iceperch.service
install -Dm644 debian/iceperch.iceperch-camera.service %{buildroot}%{_unitdir}/iceperch-camera.service

%post
%{_prefix}/lib/iceperch/package-helper migrate || :
%systemd_post iceperch-camera.service
%systemd_user_post iceperch.service
# Fedora's presets leave new units disabled; the camera and the per-user service are the point of the package.
if [ $1 -eq 1 ]; then
    systemctl enable iceperch-camera.service >/dev/null 2>&1 || :
    systemctl --global enable iceperch.service >/dev/null 2>&1 || :
fi
%{_prefix}/lib/iceperch/package-helper camera || :
%{_prefix}/lib/iceperch/package-helper start-users || :

%preun
if [ $1 -eq 0 ]; then %{_prefix}/lib/iceperch/package-helper stop-users || :; fi
%systemd_preun iceperch-camera.service
%systemd_user_preun iceperch.service

%postun
if [ $1 -eq 0 ]; then
    for f in /etc/modprobe.d/*.disabled-by-iceperch /etc/modprobe.d/*.disabled-by-phonecam; do
        [ -e "$f" ] || continue
        orig=${f%%.disabled-by-iceperch}; orig=${orig%%.disabled-by-phonecam}
        [ -e "$orig" ] || mv "$f" "$orig"
    done
fi
%systemd_postun iceperch-camera.service
%systemd_user_postun iceperch.service

%files
%license LICENSE
%{_bindir}/iceperch
%{_prefix}/lib/iceperch/
%{_modprobedir}/iceperch.conf
%{_modulesloaddir}/iceperch.conf
%{_userunitdir}/iceperch.service
%{_unitdir}/iceperch-camera.service

%changelog
* Fri Dec 11 2026 Iceperch <hello@iceperch.com> - 0.2.0-1
- First Fedora package
