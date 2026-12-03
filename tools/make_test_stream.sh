#!/bin/bash
cd "$(dirname "$0")"
for enc in "nvh264enc gop-size=30 bframes=0" "openh264enc gop-size=30 bitrate=8000000 complexity=0"; do
  rm -f vid/test.h264
  timeout 90 gst-launch-1.0 -q videotestsrc num-buffers=90 pattern=smpte ! video/x-raw,width=2200,height=1440,framerate=30/1 ! videoconvert ! $enc ! h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au ! filesink location=vid/test.h264 2>&1 | tail -2
  echo "enc=[$enc] size=$(stat -c %s vid/test.h264 2>/dev/null)"
  [ -s vid/test.h264 ] && break
done
