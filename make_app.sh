#!/bin/sh
# Construit « Retake.app » (double-clic = fenêtre de l'outil). L'app lance le code de ce dossier :
# ne pas déplacer le dossier, ou relancer ce script après l'avoir déplacé.
# Prérequis : brew install ffmpeg node
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$DIR/Retake.app"

# Icône : V aux couleurs des deux équipes (icon.png, et icon.ico pour Windows)
"$DIR/.venv/bin/python" -I "$DIR/make_icon.py"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
ICONSET="$(mktemp -d)/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$DIR/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$DIR/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Retake</string>
  <key>CFBundleDisplayName</key><string>Retake</string>
  <key>CFBundleIdentifier</key><string>io.github.retake</string>
  <key>CFBundleExecutable</key><string>retake</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
EOF

# Journal hors du dossier du projet : s'il est dans Téléchargements, macOS en protège l'accès
cat > "$APP/Contents/MacOS/retake" <<EOF
#!/bin/sh
LOG="\$HOME/Library/Logs/Retake.log"
echo "--- \$(date) lancement" >> "\$LOG"
# arch : un bundle dont l'exécutable est un script est lancé sous Rosetta, or le venv est compilé pour Apple Silicon
exec arch -arm64 "$DIR/.venv/bin/python" -I "$DIR/app.py" >> "\$LOG" 2>&1
EOF
chmod +x "$APP/Contents/MacOS/retake"
codesign --force --deep -s - "$APP"  # signature locale, sinon macOS peut refuser de lancer le bundle
echo "OK : $APP"
