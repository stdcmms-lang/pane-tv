#!/bin/bash
# Run the exact iOS XCTest geometry tests on macOS; no ARKit runtime or simulator required.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$PWD/ios/build/math-tests"
DEV="$(xcode-select -p)/Platforms/MacOSX.platform/Developer"
BUNDLE="$OUT/PoseMathTests.xctest"
mkdir -p "$BUNDLE/Contents/MacOS"
xcrun swiftc -emit-library -emit-module -enable-testing -module-name TVWindowTracker \
  -module-cache-path "$PWD/ios/build/ModuleCache-mac.noindex" ios/Tracker/PoseMath.swift \
  -emit-module-path "$OUT/TVWindowTracker.swiftmodule" -o "$OUT/libTVWindowTracker.dylib"
cat > "$BUNDLE/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>CFBundleExecutable</key><string>PoseMathTests</string>
<key>CFBundleIdentifier</key><string>com.panetv.math-tests</string>
<key>CFBundlePackageType</key><string>BNDL</string></dict></plist>
PLIST
xcrun swiftc -emit-library -module-name PoseMathTests -module-cache-path "$PWD/ios/build/ModuleCache-mac.noindex" \
  -F "$DEV/Library/Frameworks" -I "$DEV/usr/lib" -L "$DEV/usr/lib" \
  -Xlinker -rpath -Xlinker "$DEV/Library/Frameworks" -Xlinker -rpath -Xlinker "$DEV/usr/lib" \
  -I "$OUT" -L "$OUT" -lTVWindowTracker -Xlinker -rpath -Xlinker "$OUT" \
  ios/Tests/PoseMathTests.swift -o "$BUNDLE/Contents/MacOS/PoseMathTests"
xcrun xctest "$BUNDLE"
