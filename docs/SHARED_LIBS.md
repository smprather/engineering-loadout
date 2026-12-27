# Vendored Shared Libraries

Runtime dependencies vendored alongside binaries -- no system library assumptions.

## Always installed (unclaimed stems)

A `lib64` file that no package claims is installed with every selection that
installs libraries.

| Library | Provides |
|---------|---------|
| `libncurses.so.6` | Terminal UI (gnuplot, htop) |
| `libreadline.so.7` | GNU readline (gnuplot, bash) |
| `libtinfo.so.6` | Terminal info (ncurses) |
| `libssl.so.1.1` | OpenSSL 1.1 TLS (Qt5Network, ruby's openssl.so). Hosts with openssl 3 have no `.so.1.1` at all. EL8 `openssl-libs` rpm, unclaimed stem so it lands with every lib64 selection |
| `libcrypto.so.1.1` | OpenSSL 1.1 crypto (same consumers; libssl NEEDs it). Same source/shape as libssl.so.1.1 |
| `libcrypt.so.1` | libxcrypt (EL8 `libxcrypt` rpm; XCRYPT_2.0 symbols, NEEDED = glibc only). ruby NEEDs it; hosts on libxcrypt 4.4.36+ ship `libcrypt.so.2` only and have no `.so.1`. Unclaimed stem so it lands with every lib64 selection, same as libssl/libcrypto.so.1.1 |
| `libpcap.so.1` | Packet capture (nethogs); built from source with rdma/bluetooth/dbus disabled |

## Installed with the package that declares them

A library listed in a package's `libs` is installed with that package (and its
dependents).

| Library | Provides | Declared by |
|---------|---------|---------|
| `libbz2.so.1` | bzip2 compression | `openroad`, `gui_libs`, `iverilog` |
| `libevent_core-2.1.so.6` | Event loop (tmux) | `tmux` |
| `libexpat.so.1` | XML parsing | `gui_libs` |
| `libfontconfig.so.1` | Font discovery (xterm) | `gui_libs` |
| `libfreetype.so.6` | Font rasterizer shared by every GUI/terminal tool (xterm, st, gvim, Qt5, GTK3, cairo, pango, firefox, pdftotext). **Source-built**, not shanghai'd from EL8 -- see `build/build-freetype.sh` | `gui_libs` |
| `libICE.so.6` | Inter-Client Exchange (X11) | `gui_libs` |
| `libjq.so` | jq shared library | `jq` |
| `libonig.so.5` | Oniguruma regex (jq) | `jq` |
| `libpng16.so.16` | PNG image support (xterm) | `gui_libs` |
| `libSM.so.6` | Session Management (X11) | `gui_libs` |
| `libuuid.so.1` | UUID generation | `gui_libs` |
| `libX11.so.6` | Core X11 client library | `gui_libs` |
| `libXau.so.6` | X11 authorization | `gui_libs` |
| `libXaw.so.7` | X11 Athena Widgets (xterm UI) | `gui_libs` |
| `libxcb.so.1` | X protocol C-language Binding | `gui_libs` |
| `libXext.so.6` | X11 extensions | `gui_libs` |
| `libXft.so.2` | X FreeType font rendering | `gui_libs` |
| `libXinerama.so.1` | Multi-monitor extension | `gui_libs` |
| `libXmu.so.6` | X11 miscellaneous utilities | `gui_libs` |
| `libXpm.so.4` | X PixMap (xterm icon) | `gui_libs` |
| `libXrender.so.1` | X Render extension | `gui_libs` |
| `libXt.so.6` | X Toolkit Intrinsics | `gui_libs` |
| `libxxhash.so.0` | Fast non-cryptographic hash | `rsync` |
| `libz.so.1` | zlib compression | `fio`, `gui_libs`, `magic`, `yosys` |

## `gui_libs` package (~95 libs)

Part of `@shared`; GUI packages pull it in. Targets headless compute farm / LSF
nodes that have no GUI libraries but run GUI tools with `DISPLAY` forwarded
back to a workstation. All patchelf'd with `$ORIGIN` RPATH so they find each
other in `~/.local/lib64/`.

- **Qt5 5.15.3**: `libQt5Core`, `libQt5Gui`, `libQt5Widgets`, `libQt5DBus`,
  `libQt5Network`, `libQt5PrintSupport`, `libQt5XcbQpa`, `libQt5Xml`,
  `libQt5WaylandClient` + platform plugins `libqxcb.so`,
  `libqwayland-generic.so` (flat in `~/.local/lib64/`).
- **GTK3 3.22**: `libgtk-3`, `libgdk-3`, `libgdk_pixbuf-2.0`, `libatk-1.0`,
  `libatk-bridge-2.0`, `libatspi`.
- **ICU 60**: `libicudata`, `libicui18n`, `libicuuc` (~27 MB). **Not only Qt5's**:
  `openroad` NEEDs all three (its SWIG `*_py` modules link the ICU-using python
  prefix) and declares them in its registry `libs`, so a minimal
  `openroad` + `portable-python` install pulls them in too. Two packages owning
  one payload path is the accepted pattern here (`libz.so.1` is declared by fio,
  gui_libs and yosys; `libffi.so.6` by gui_libs and yosys) — but the
  DECLARATION is what matters: these shipped in the payload for months while
  openroad did not list them, and a minimal install died with `error while
  loading shared libraries: libicudata.so.60`.
- **Cairo/Pango**: `libcairo`, `libpango-1.0`, `libharfbuzz`, `libfribidi`,
  `libgraphite2`.
- **xcb extensions**: `libxcb-icccm`, `libxcb-image`, `libxcb-keysyms`,
  `libxcb-randr`, `libxcb-render`, `libxcb-render-util`, `libxcb-shape`,
  `libxcb-shm`, `libxcb-sync`, `libxcb-util`, `libxcb-xfixes`,
  `libxcb-xinerama`, `libxcb-xinput`, `libxcb-xkb`.
- **Wayland**: `libwayland-client`, `libwayland-cursor`, `libwayland-egl`.
- **xkbcommon**: `libxkbcommon`, `libxkbcommon-x11`.
- **glib2 family**: `libglib-2.0`, `libgobject-2.0`, `libgio-2.0`,
  `libgmodule-2.0`, `libgthread-2.0`.
- **Fonts**: `libfontconfig`, `libfreetype`, `libpixman-1`, `libpng16`.

### WSLg cursor bug

Qt5's XCB backend corrupts XWayland's global cursor state (all X11 apps in
the session lose their cursor). Fix: add `export QT_QPA_PLATFORM=wayland`
to `~/.config/bash/user/bashrc`. The Wayland backend (included in
`gui_libs`) routes cursor management through the compositor directly,
bypassing XWayland.
