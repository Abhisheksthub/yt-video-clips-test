"""Shotcut-compatible MLT XML and a Kdenlive project wrapper."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

FPS = 30


def _write_freeze(source: Path, at: float, duration: float, dest: Path) -> None:
    import subprocess
    frame = dest.with_suffix(".jpg")
    subprocess.run(["ffmpeg", "-y", "-ss", f"{at:.3f}", "-i", str(source), "-frames:v", "1", "-update", "1", str(frame)],
                   capture_output=True)
    subprocess.run(["ffmpeg", "-y", "-loop", "1", "-i", str(frame), "-t", f"{duration:.3f}", "-r", "30",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", str(dest)], capture_output=True)


def _frames(seconds: float) -> int:
    return max(1, int(round(float(seconds) * FPS)))


def build_mlt(project: dict, dest: Path) -> Path:
    width, height = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}.get(
        project.get("aspect") or "9:16", (1080, 1920)
    )
    clips = {c["id"]: c for c in project.get("clips") or []}
    timeline = project.get("timeline") or []
    song = (project.get("song") or {}).get("file") or ""
    root = ET.Element("mlt", {
        "LC_NUMERIC": "C",
        "version": "7.22.0",
        "title": "Shotcut",
    })
    ET.SubElement(root, "profile", {
        "description": "ReelForge",
        "width": str(width),
        "height": str(height),
        "progressive": "1",
        "sample_aspect_num": "1",
        "sample_aspect_den": "1",
        "display_aspect_num": str(width),
        "display_aspect_den": str(height),
        "frame_rate_num": str(FPS),
        "frame_rate_den": "1",
        "colorspace": "709",
    })
    from . import montage_speed
    prepared = []
    producer_i = 0
    for slot in timeline:
        clip = clips.get(slot.get("clip_id") or "")
        if not clip:
            continue
        span = max(0.2, float(slot["end"]) - float(slot["start"]))
        src_cursor = float(slot.get("in") or 0)
        source = slot.get("render_file") or clip["file"]
        segments = montage_speed.ramp_segments(
            span, float(slot.get("speed") or 1), slot.get("ramp_in"), slot.get("ramp_out"),
            bool(slot.get("reverse")), bool(slot.get("freeze")),
        )
        for segment in segments:
            speed = float(segment["speed"] or 1)
            producer = ET.SubElement(root, "producer", {"id": f"producer{producer_i}"})
            if segment.get("freeze"):
                freeze_path = Path(source).with_name(f"{Path(source).stem}-freeze-{producer_i}.mp4")
                _write_freeze(Path(source), src_cursor, float(segment["duration"]), freeze_path)
                ET.SubElement(producer, "property", {"name": "resource"}).text = str(freeze_path)
                ET.SubElement(producer, "property", {"name": "mlt_service"}).text = "avformat"
                warp_in = 0.0
            else:
                ET.SubElement(producer, "property", {"name": "mlt_service"}).text = "timewarp"
                ET.SubElement(producer, "property", {"name": "warp_speed"}).text = f"{speed:.3f}"
                ET.SubElement(producer, "property", {"name": "resource"}).text = f"{speed:.3f}:{source}"
                warp_in = src_cursor / max(abs(speed), 0.01)
            ET.SubElement(producer, "property", {"name": "shotcut:caption"}).text = clip.get("name") or "Clip"
            prepared.append((producer_i, slot, warp_in, float(segment["duration"]), bool(segment.get("freeze")), src_cursor))
            if not segment.get("freeze"):
                src_cursor += float(segment["duration"]) * abs(speed)
            producer_i += 1
    if song:
        producer = ET.SubElement(root, "producer", {"id": "song"})
        ET.SubElement(producer, "property", {"name": "resource"}).text = song
        ET.SubElement(producer, "property", {"name": "mlt_service"}).text = "avformat"
    playlist = ET.SubElement(root, "playlist", {"id": "playlist0"})
    ET.SubElement(playlist, "property", {"name": "shotcut:video"}).text = "1"
    ET.SubElement(playlist, "property", {"name": "shotcut:name"}).text = "V1"
    for i, slot, src_in, span, freeze, freeze_at in prepared:
        start_frame = max(0, int(round(src_in * FPS)))
        frame_count = max(1, int(round(span * FPS)))
        if freeze:
            start_frame = 0
        entry = ET.SubElement(playlist, "entry", {
            "producer": f"producer{i}",
            "in": str(start_frame),
            "out": str(start_frame + frame_count - 1),
        })
        if freeze:
            ET.SubElement(entry, "property", {"name": "reelForge:freeze"}).text = f"{span:.3f}"
        ET.SubElement(entry, "property", {"name": "reelForge:transition"}).text = str(slot.get("transition") or "hard")
    audio = ET.SubElement(root, "playlist", {"id": "playlist1"})
    ET.SubElement(audio, "property", {"name": "shotcut:audio"}).text = "1"
    ET.SubElement(audio, "property", {"name": "shotcut:name"}).text = "A1"
    if song:
        total = float(timeline[-1]["end"]) if timeline else 1
        ET.SubElement(audio, "entry", {"producer": "song", "in": "0", "out": str(max(0, _frames(total) - 1))})
    tractor = ET.SubElement(root, "tractor", {"id": "tractor0", "title": "Shotcut"})
    multi = ET.SubElement(tractor, "multitrack")
    ET.SubElement(multi, "track", {"producer": "playlist0"})
    ET.SubElement(multi, "track", {"producer": "playlist1", "hide": "video"})
    # Transition choices travel with the project so Shotcut/Kdenlive can show the intended join.
    seen = set()
    for i, slot, _src_in, _span, _freeze, _at in prepared[1:]:
        key = slot.get("slot") or i
        if key in seen:
            continue
        seen.add(key)
        ET.SubElement(tractor, "property", {"name": f"reelForge:transition{i}"}).text = str(slot.get("transition") or "crossfade")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(dest, encoding="utf-8", xml_declaration=True)
    return dest


def build_kdenlive(project: dict, mlt_path: Path, dest: Path) -> Path:
    """Kdenlive opens MLT XML. Wrap the Shotcut project with Kdenlive document properties."""
    mlt = mlt_path.read_text(encoding="utf-8")
    # Insert kdenlive doc properties after the root tag.
    props = (
        '\n  <property name="kdenlive:docproperties.version">1.1</property>'
        '\n  <property name="kdenlive:docproperties.kdenliveversion">23.08</property>'
        f'\n  <property name="kdenlive:docproperties.profile">ReelForge {escape(project.get("aspect") or "9:16")}</property>'
        '\n  <property name="kdenlive:docproperties.decimalPoint">.</property>\n'
    )
    marker = mlt.find("<mlt ")
    if marker >= 0:
        end = mlt.find(">", marker)
        mlt = mlt[:end + 1] + props + mlt[end + 1:]
    dest.write_text(mlt, encoding="utf-8")
    return dest


def inspect_mlt(path: Path) -> dict:
    tree = ET.parse(path)
    root = tree.getroot()
    entries = root.findall("./playlist[@id='playlist0']/entry")
    transitions = [p for p in root.findall("./tractor/property") if (p.get("name") or "").startswith("reelForge:transition")]
    if not transitions:
        transitions = [p for p in root.findall("./playlist/entry/property") if p.get("name") == "reelForge:transition"]
    warps = [p for p in root.findall("./producer") if (p.findtext("property") or "") == "timewarp"
             or any((prop.text or "") == "timewarp" for prop in p.findall("property"))]
    return {"clips": len(entries), "transitions": len(transitions), "timewarps": len(warps), "root": root.tag}
