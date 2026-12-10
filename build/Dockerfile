# Build-machine image for build/build-*.sh and the payload-maintenance
# scripts (strip-all-elf-binaries, gen-content-manifest, gen-installed-sizes,
# gen-readme-table).
#
# GRAND PLATFORM IMAGE DOCTRINE. This image is the EL8 build PLATFORM, not a
# thin dnf layer. End state: `docker run loadout-build <any build-*.sh>`
# works with ZERO dynamic installs -- every tool a supported target's build
# needs is baked here. Incremental rule: EACH TIME a target is rebuilt, any
# boilerplate the build script had to `dnf install` on the fly gets absorbed
# into this Dockerfile in the same change, so the NEXT rebuild of that target
# (and anyone else's) finds it preinstalled. Never leave a build-*.sh whose
# real-world flow still shells out to dnf mid-build. (Runtime deps of the
# thing being built stay out; only the BUILD-TIME toolchain/devel closure
# belongs here.)
#
# WHY THIS EXISTS. Every bundled binary's glibc floor, its libevent_core's
# stray libcrypto.so.1.1 dependency (see build/build-libevent-core.sh), and
# every SONAME choice in payload/ was decided against EL8's toolchain, and the
# glibc 2.28 floor is a LINK-TIME property only an EL8 userland guarantees.
# The dev platform moved 2026-09-01 from AlmaLinux 8.10 WSL2 to CachyOS
# (Arch-family, glibc 2.44, kernel 6.x), which makes this container THE build
# machine. Cross-compiling from the Arch host is forbidden: configure/run
# probes execute target binaries and would probe the host (kernel 6.x, glibc
# 2.44) -- the build-box-masking bug class. Running the maintenance scripts
# natively is not a style choice either -- it silently reintroduces exactly
# the bug this file exists to prevent. Two mechanisms, both confirmed the hard
# way: (1) every payload archive is xz `-6 -T1` on purpose -- xz >= 5.6
# defaults to `-T0`, whose block layout depends on the host's core count, so
# compressing natively yields different bytes and a manifest diff; (2) the
# pre-xz analogue was a bzip2 1.0.8-vs-1.0.6 round-trip mismatch -- running
# strip-all-elf-binaries on the native Arch/CachyOS host repacked 29 unrelated
# payload archives with different bytes and timestamps despite identical
# extracted content, a diff with nothing to do with whatever binary you meant
# to touch. Do all compiling/packaging/payload-mutating work in this container
# via build/build-shell; do everyday development (shell configs, testing the
# installer, day-to-day loadout use) natively -- that native/foreign-platform
# gap is the whole point of running loadout on a non-EL8 box in the first
# place.
#
# LLVM 23 (portable-python's PGO/LTO/BOLT toolchain) is NOT baked in: it
# lives at ~/.local/bin on the host and runs fine inside this container
# (built against an old loader floor) -- bind-mount ~/.local read-only when
# a build needs it. docs/BUILD_LLVM_EL8.md documents the in-EL8 alternative.
#
# NOTE: --network=none is a TEST-time rule (Tier 3 gates, automated docker
# runs). Image builds and dnf INSIDE this container may use the network.
#
# What's NOT baked in, deliberately:
#   - python3.15: loadout self-hosts it. `./loadout` (bind-mounted at /repo)
#     bootstraps its own interpreter from payload/<platform>/portable-python-*
#     .tar.xz on first run -- offline, no dnf package needed. `./loadout
#     install patchelf` gets you a payload-identical patchelf the same way if
#     you'd rather not rely on the dnf one below.
#   - cargo/rustc/uv: build-rust.sh and friends manage their own toolchains
#     (rustup, uv's self-installer); a distro rust package would be the wrong
#     version and give a false sense of coverage.
#   - gcc-toolset-14 is installed but NOT enabled by default in the image --
#     build/lib.sh's loadout_enable_gcc_toolset sources
#     /opt/rh/gcc-toolset-14/enable itself when a build script needs GCC 14
#     instead of the base gcc 8.5.0. This matches how the real build machine
#     behaves (enabled only in the interactive user bashrc, not system-wide).
#
# Usage: see build/build-shell (thin docker-run wrapper). Bind-mount the repo
# at /repo rather than COPYing it in, so the image stays reusable across repo
# changes and never goes stale:
#   docker build -t loadout-build -f build/Dockerfile build/
#   docker run --rm -it -v "$(pwd):/repo" -w /repo loadout-build

FROM almalinux:8.10

# *-source repos: needed for `dnf download --source <pkg>` (the
# rpmbuild-from-source-RPM pattern used by build-xephyr-openssl-free.sh and
# any future "shanghai'd binary has an unwanted dependency baked into its
# EL8 build, rebuild it properly" fix -- see that script's header for the
# worked example). Cheap to always have enabled; dnf only hits them on
# `download --source`.
RUN dnf install -y -q epel-release \
    && dnf config-manager --set-enabled powertools \
    && dnf config-manager --set-enabled appstream-source baseos-source \
        powertools-source ha-source resilientstorage-source \
    && dnf install -y -q \
        # Core toolchain (base gcc 8.5.0; scripts opt into gcc-toolset-14
        # themselves via loadout_enable_gcc_toolset when they need GCC 14).
        gcc gcc-c++ make \
        gcc-toolset-14 gcc-toolset-14-gcc-c++ \
        # Autotools + friends most build-*.sh scripts configure/autogen with.
        # cmake deliberately NOT here: EL8's 3.26 has the nvim-blocking bug
        # class (and builds take ~30 min) -- a current Kitware cmake is
        # installed from the official binary tarball in the layer below.
        autoconf automake libtool pkgconf-pkg-config \
        bison flex gperf \
        # ninja: nvim (-G Ninja) and friends; small, no reason to hand-install.
        ninja-build \
        # nvim + gettext consumers.
        gettext gettext-devel \
        # Packaging: strip/readelf (binutils), patchelf (RPATH surgery),
        # bzip2/gzip/zstd/tar/cpio (archive formats used across payload/),
        # rpm2cpio (extracting vendor RPMs without installing them),
        # rpmbuild/dnf-plugins-core (dnf download --source + rpmbuild -bp,
        # for rebuilding a shanghai'd RPM from its own source + RH patches).
        binutils patchelf bzip2 gzip zstd tar cpio rpm-build dnf-plugins-core \
        # rsync: oxcaml-compiler's `make install` copies its tree with rsync
        # (build-strace-ui.sh probe, 2026-09-05 -- install dies 127 without).
        rsync \
        # portable-python BUILD.md prerequisites: perl-IPC-Cmd / perl-Time-Piece
        # are required by CPython's configure; openssl-devel is needed to build
        # OpenSSL 3.5.x from source alongside the system one.
        perl-IPC-Cmd perl-Time-Piece openssl-devel \
        # Misc scripts (loadout_require_cmds) call directly. coreutils is
        # already present as coreutils-single in the base image -- naming it
        # explicitly conflicts with that package.
        git curl file which patch systemtap-sdt-devel \
        # The "Notable devel packages already installed" list in
        # build/ADDING_BINARIES.md -- X11 stack, image/font/text libs, and
        # the general-purpose compression/parsing libs several build
        # scripts link against.
        libX11-devel libXext-devel libXrender-devel libXft-devel \
        libXrandr-devel libXi-devel libXcursor-devel libXfixes-devel \
        libXinerama-devel libXtst-devel libXcomposite-devel libXdamage-devel \
        cairo-devel pango-devel readline-devel ncurses-devel \
        libpng-devel freetype-devel fontconfig-devel bzip2-devel \
        expat-devel libuuid-devel zlib-devel libwebp-devel libtiff-devel \
        libjpeg-turbo-devel glib2-devel harfbuzz-devel fribidi-devel \
        pixman-devel pcre-devel pcre2-devel openssl-devel openssl3-devel \
        elfutils-libelf-devel libxml2-devel xxhash-devel lz4-devel \
        libevent-devel libffi-devel libselinux-devel libgcrypt-devel \
        libunwind-devel \
        # xorg-server (Xephyr) build closure: see
        # build-xephyr-openssl-free.sh's header for the full rationale.
        xorg-x11-util-macros xorg-x11-proto-devel xorg-x11-font-utils \
        xorg-x11-xtrans-devel libXfont2-devel libXau-devel libxkbfile-devel \
        libXres-devel libfontenc-devel libXdmcp-devel libdmx-devel \
        libXmu-devel libXpm-devel libXaw-devel libXv-devel \
        libpciaccess-devel mesa-libGL-devel mesa-libEGL-devel \
        mesa-libgbm-devel libdrm-devel kernel-headers pam-devel \
        audit-libs-devel libudev-devel \
        xcb-util-devel xcb-util-image-devel xcb-util-wm-devel \
        xcb-util-keysyms-devel xcb-util-renderutil-devel libxshmfence-devel \
        dbus-devel libepoxy-devel systemd-devel \
        # Qt5 (gui_libs) build closure: see build-qt5network-openssl3.sh.
        # Plus the Qt5 -devel set every Qt build (klayout, nvim-qt, flameshot,
        # nedit-ng) declares as a prerequisite -- qttools (lupdate/lrelease)
        # and qtxmlpatterns ("Unknown module(s) in QT: xmlpatterns") are the
        # two everyone misses.
        libxcb-devel libSM-devel libICE-devel cups-devel \
        libxkbcommon-devel libxkbcommon-x11-devel sqlite-devel \
        gtk3-devel krb5-devel cyrus-sasl-devel openldap-devel \
        # xfce4-terminal source-build mode (build/build-xfce4-terminal.sh
        # --source): configure needs these Xfce/VTE devel pkg-config files.
        libxfce4ui-devel libxfce4util-devel xfconf-devel vte291-devel \
        intltool desktop-file-utils \
        qt5-qtbase-devel qt5-qtsvg-devel qt5-qttools-devel \
        qt5-qtxmlpatterns-devel \
        # Per-target prerequisites absorbed from build-*.sh headers (the
        # grand-image rule: prereqs named in a script get baked here the
        # next time that target is rebuilt -- this is the first sweep):
        # fio, sqlite, ngspice, verilator, yosys, zsh, openssh, tmux:
        libaio-devel readline-devel fftw-devel help2man autoconf-archive \
        # firefox's decode-only FFmpeg codec bundle (build-firefox.sh):
        # nasm is FFmpeg's asm assembler; bsdtar extracts the Alma RPMs for
        # the --from-rpms staging path inside the container.
        nasm bsdtar \
        # klayout's ruby-plugin build needs ruby headers (probe with
        # --disable-gems; see AGENTS.md klayout entry):
        ruby-devel \
        # nethogs (build-simple-c.sh): libpcap is its packet-capture backend.
        # The -devel headers are BUILD-side only -- the runtime libpcap.so.1
        # is bundled into payload/lib64 separately (it is present on EL8 base
        # but NOT guaranteed on newer hosts, so it cannot be assumed).
        libpcap-devel \
        # tcl (expect), tk (xschem: its Makefile.conf.in requires the tk
        # script node, so configure aborts without it) and a python3 for
        # host-driven build tooling:
        tcl-devel tk-devel python3 \
        # Node-based stage smokes (typescript-language-server, pyright) run the
        # bundled Node in-container; it NEEDs libatomic.so.1, a host contract
        # supplied by EL8 BaseOS that stock almalinux images lack.
        libatomic \
        # marktext (build-marktext.sh): the shanghai bundle co-locates an
        # NSS/NSPR + libsecret + libxkbfile + cups/avahi runtime closure, so
        # the EL8 runtime rpms must be present to copy from (the script reads
        # them via ldconfig -- it never shells out to dnf).  Note libxkbfile's
        # RUNTIME rpm is separate from the -devel package above.  cups-libs +
        # avahi-libs are deliberately explicit: stock almalinux:8.10 does NOT
        # install them, which is why the first cut shipped without co-locating
        # libcups and failed Tier 3.
        nss nspr libsecret libxkbfile cups-libs avahi-libs \
        # marktext stage-verify runs the real app under a virtual display
        # (a --version banner alone does not load native-keymap -- verified),
        # and magic's maps a Tk window; both inspect it with xwininfo -- so a
        # headless X server plus an inspection client are prerequisites.
        xorg-x11-server-Xvfb xdpyinfo xwininfo \
    && dnf clean all

# Current CMake from Kitware's official binary tarball, shadowing the removed
# dnf cmake. Why: EL8 powertools ships cmake 3.26, which has the nvim-blocking
# bug class (nvim's cmake.deps + -G Ninja configurations fail), and building
# cmake from source takes ~30 minutes every image rebuild. The Kitware tarball
# is an official static-ish release built against a conservative glibc floor,
# needs no compile, and is verified by `cmake --version` right after install.
# Bumping: change CMAKE_VERSION and CMAKE_SHA256 together (the tarball is
# sha256-verified at build), rebuild the image (build/build-shell does it).
ARG CMAKE_VERSION=4.4.3
ARG CMAKE_SHA256=d6c83076c575bc00b823522ac974bda66d0af05d6ddc30e739c12385cf32c6cc
RUN curl -fsSL -o /tmp/cmake.tar.gz \
        "https://github.com/Kitware/CMake/releases/download/v${CMAKE_VERSION}/cmake-${CMAKE_VERSION}-linux-x86_64.tar.gz" \
    && echo "${CMAKE_SHA256}  /tmp/cmake.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/cmake.tar.gz -C /opt \
    && ln -sf /opt/cmake-${CMAKE_VERSION}-linux-x86_64/bin/cmake /usr/local/bin/cmake \
    && ln -sf /opt/cmake-${CMAKE_VERSION}-linux-x86_64/bin/ctest /usr/local/bin/ctest \
    && ln -sf /opt/cmake-${CMAKE_VERSION}-linux-x86_64/bin/cpack /usr/local/bin/cpack \
    && rm /tmp/cmake.tar.gz \
    && cmake --version

# opam: OCaml package manager, needed by build-strace-ui.sh (OxCaml switch).
# Static upstream binary, no distro package involved.
ARG OPAM_VERSION=2.5.2
ARG OPAM_SHA256=edfca2630c373b44b7ee1c2f81cd8dcf67468d0db57d6c02158de553ac63dbd4
RUN curl -fsSL -o /usr/local/bin/opam \
        "https://github.com/ocaml/opam/releases/download/${OPAM_VERSION}/opam-${OPAM_VERSION}-x86_64-linux" \
    && echo "${OPAM_SHA256}  /usr/local/bin/opam" | sha256sum -c - \
    && chmod +x /usr/local/bin/opam \
    && opam --version

# Meson for the bitwuzla source build: EL8 powertools ships meson 0.58.2 and
# bitwuzla's meson.build rejects anything < 0.64. python3.12 is already in the
# image; the pinned meson installs into /usr/local/bin, which precedes
# /usr/bin on the default PATH. 1.11.1 is current-stable-adjacent and supports
# python3.12 (requires-python >= 3.7); verified against bitwuzla 0.9.1.
ARG MESON_VERSION=1.11.1
RUN dnf install -y -q python3.12-pip \
    && python3.12 -m pip install -q --no-cache-dir "meson==${MESON_VERSION}" \
    && meson --version

# GNU autoconf 2.72 alongside the distro 2.69 (which stays installed --
# other builds may rely on it). oxcaml-compiler's configure.ac requires
# >= 2.71 (build-strace-ui.sh probe, 2026-09-05). /usr/local/bin precedes
# /usr/bin on the default PATH, so this shadows 2.69 unless a script asks
# for the old one explicitly.
ARG AUTOCONF_VERSION=2.72
ARG AUTOCONF_SHA256=ba885c1319578d6c94d46e9b0dceb4014caafe2490e437a0dbca3f270a223f5a
RUN curl -fsSL -o /tmp/autoconf.tar.xz \
        "https://ftp.gnu.org/gnu/autoconf/autoconf-${AUTOCONF_VERSION}.tar.xz" \
    && echo "${AUTOCONF_SHA256}  /tmp/autoconf.tar.xz" | sha256sum -c - \
    && tar -xf /tmp/autoconf.tar.xz -C /tmp \
    && cd /tmp/autoconf-${AUTOCONF_VERSION} \
    && ./configure --prefix=/usr/local \
    && make -j"$(nproc)" \
    && make install \
    && cd /tmp && rm -rf /tmp/autoconf.tar.xz /tmp/autoconf-${AUTOCONF_VERSION} \
    && autoconf --version | head -1

# Scratch mount point for build-python-loaded.sh, which bind-mounts its
# inputs under /work and runs --user <host uid>: makedirs there need a
# pre-existing world-writable /work (the image fs root is root-owned).
RUN mkdir -p /work && chmod 1777 /work

WORKDIR /repo
