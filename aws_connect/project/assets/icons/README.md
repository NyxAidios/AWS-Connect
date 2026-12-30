# Icon Assets

Place icon files here so packaging and PyInstaller can pick them up.

Required filenames:
- `hicolor/<size>/apps/aws-connect.png` (Linux desktop icons at each supplied size)
- `hicolor/scalable/apps/aws-connect.svg` (approved Linux scalable icon)
- `aws-connect.ico` (Windows EXE icon)
- `aws-connect.icns` (macOS app icon)

`aws-connect.svg` is the editable SVG source. Export each PNG from Inkscape at
its intended pixel size into `hicolor/<size>/apps/`. ICO/ICNS assembly uses these
individual exports without resizing. The frozen spec uses the PNG at
`hicolor/1024x1024/apps/aws-connect.png` for the Linux executable icon and bundles
it as `aws-connect.png` at the resource root for Qt fallback on every platform.
Source-mode PNG fallback reads that same hicolor asset. Windows retains the ICO
and macOS retains the ICNS app icon.

Notes:

- The Linux `.desktop` file uses the icon name `aws-connect`.

- Native Linux packages preserve the source tree's paths relative to `hicolor`,
  copying each source size into
  `/usr/share/icons/hicolor/<size>/apps/aws-connect.png` with mode `0644`.
  The source already contains the `apps` directories required for theme lookup;
  staging does not add another directory layer.
  For openSUSE RPMs, `hicolor-icon-theme` owns these directories and is required
  both at build time and at runtime.

- Native Linux packages also install the approved SVG unchanged at
  `/usr/share/icons/hicolor/scalable/apps/aws-connect.svg` with mode `0644`.

- Missing Linux PNGs or the approved SVG fail package staging. Source archives
  retain these assets, but installed Python packages exclude the project tree.

## Conversion Commands

Run these Bash examples from this directory.

### Linux PNGs

```bash
for size in 16 24 32 48 64 96 128 256 512 1024; do
  mkdir -p "hicolor/${size}x${size}/apps"
  magick -background none aws-connect.svg -resize "${size}x${size}" \
    "hicolor/${size}x${size}/apps/aws-connect.png"
done
```

### Scalable SVG

[aws-connect.svg](hicolor/scalable/apps/aws-connect.svg) is the approved
scalable Linux logo. Native Linux packages install it alongside all supplied PNG
sizes. Only this canonical SVG is installed, not component or variant artwork.
The source remains editable and may retain text, fonts, and editor metadata.

Inspect the artwork on light and dark backgrounds after changes. CI checks the
SVG root and a valid scalable viewport, not path count, file size, text, or
editor-specific elements. Packaging regressions check the exact installed file
set, source bytes, `0644` permissions, and missing-asset failures.

### Windows ICO

Requires ImageMagick. Combine the Inkscape-exported sizes up to 256px directly;
do not use `icon:auto-resize` or resize the 1024px PNG.

```bash
magick \
  hicolor/{16x16,24x24,32x32,48x48}/apps/aws-connect.png \
  hicolor/{64x64,96x96,128x128,256x256}/apps/aws-connect.png \
  aws-connect.ico
```

### macOS ICNS

Run on macOS using the included `iconutil`. Copy the existing exports into the
standard and Retina (`@2x`) iconset slots without resizing. Temporary files are
isolated and removed automatically.

```bash
png2icns aws-connect.icns \
  hicolor/{16x16,32x32,48x48,128x128,256x256,512x512,1024x1024}/apps/aws-connect.png
```
