"""Editable export: FCPXML, OpenTimelineIO, and a layered zip."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape


def write_fcpxml(video: Path, dest: Path, duration: float, title: str = "ReelForge") -> Path:
    frames = max(1, int(round(duration * 30)))
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.9">
  <resources>
    <format id="r1" name="FFVideoFormat1080x1920p30" frameDuration="1/30s" width="1080" height="1920"/>
    <asset id="r2" name="{escape(video.name)}" src="{escape(video.resolve().as_uri())}" start="0s" duration="{frames}/30s" hasVideo="1" hasAudio="1" format="r1"/>
  </resources>
  <library>
    <event name="{escape(title)}">
      <project name="{escape(title)}">
        <sequence format="r1" duration="{frames}/30s">
          <spine>
            <asset-clip name="{escape(title)}" ref="r2" offset="0s" duration="{frames}/30s"/>
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""
    dest.write_text(xml, encoding="utf-8")
    return dest


def write_otio(video: Path, dest: Path, duration: float, title: str = "ReelForge") -> Path:
    doc = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": title,
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "children": [{
                "OTIO_SCHEMA": "Track.1",
                "name": "V1",
                "kind": "Video",
                "children": [{
                    "OTIO_SCHEMA": "Clip.1",
                    "name": title,
                    "source_range": {
                        "OTIO_SCHEMA": "TimeRange.1",
                        "start_time": {"OTIO_SCHEMA": "RationalTime.1", "value": 0, "rate": 30},
                        "duration": {"OTIO_SCHEMA": "RationalTime.1", "value": round(duration * 30), "rate": 30},
                    },
                    "media_reference": {
                        "OTIO_SCHEMA": "ExternalReference.1",
                        "target_url": video.resolve().as_uri(),
                    },
                }],
            }],
        },
    }
    dest.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return dest


def write_zip(video: Path, dest: Path, extras: dict[str, Path] | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(video, "original.mp4")
        for name, path in (extras or {}).items():
            if path.is_file():
                zf.write(path, name)
    return dest
