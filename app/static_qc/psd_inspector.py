import os
import re
import struct
from pathlib import Path
from typing import List, Optional, Tuple

from app.core.diff_engine import normalize_unicode_strict
from .models import (
    NormRect,
    PSDAllCTAsSummary,
    PSDInspectionReport,
    PSDLayerInfo,
    SpecialInstructionRule,
)

PSB_64BIT_KEYS = {
    b"LMsk", b"Lr16", b"Lr32", b"Layr", b"Mt16", b"Mt32", b"Mtrn",
    b"Alph", b"FMsk", b"lnk2", b"FEid", b"FXid", b"PxSD",
}

ADJUSTMENT_KEYS = {
    b"SoCo", b"GdFl", b"PtFl", b"brit", b"levl", b"curv", b"expA",
    b"vibA", b"hue ", b"hue2", b"blnc", b"blwh", b"phfl", b"mixr",
    b"clrL", b"nvrt", b"post", b"thrs", b"grdm", b"selc",
}


class PSDDeepInspector:
    """Pure-Python Adobe Photoshop 8BPS (PSD/PSB) binary inspector.
    Reads Header, Image Resources (ICC Profile, Maximize Compatibility), and Layer Records
    without loading multi-hundred-MB pixel channel arrays into memory.
    """

    @staticmethod
    def inspect_header(path: str) -> Optional[dict]:
        try:
            with open(path, "rb") as f:
                hdr = f.read(26)
            if len(hdr) < 26 or hdr[:4] != b"8BPS":
                return None
            version = struct.unpack(">H", hdr[4:6])[0]
            channels = struct.unpack(">H", hdr[12:14])[0]
            height = struct.unpack(">I", hdr[14:18])[0]
            width = struct.unpack(">I", hdr[18:22])[0]
            bit_depth = struct.unpack(">H", hdr[22:24])[0]
            cm_code = struct.unpack(">H", hdr[24:26])[0]
            cm_map = {
                0: "Bitmap", 1: "Grayscale", 2: "Indexed", 3: "RGB",
                4: "CMYK", 7: "Multichannel", 8: "Duotone", 9: "Lab",
            }
            return {
                "is_psb": version == 2,
                "channels": channels,
                "width": width,
                "height": height,
                "bit_depth": bit_depth,
                "color_mode": cm_map.get(cm_code, f"Mode {cm_code}"),
                "format_detail": "PSB (Large Document)" if version == 2 else "PSD (8BPS v1)",
            }
        except Exception:
            return None

    @classmethod
    def inspect(
        cls,
        path: str,
        expected_title: str,
        applicable_rules: List[SpecialInstructionRule],
    ) -> Optional[PSDInspectionReport]:
        try:
            file_size = os.path.getsize(path)
            if file_size < 26:
                return None
            with open(path, "rb") as f:
                hdr = f.read(26)
                if len(hdr) < 26 or hdr[:4] != b"8BPS":
                    return None
                version = struct.unpack(">H", hdr[4:6])[0]
                is_psb = (version == 2)
                canvas_h = float(struct.unpack(">I", hdr[14:18])[0])
                canvas_w = float(struct.unpack(">I", hdr[18:22])[0])

                # 2. Skip Color Mode Data
                cm_len = struct.unpack(">I", f.read(4))[0]
                f.seek(cm_len, os.SEEK_CUR)

                # 3. Image Resources
                res_len = struct.unpack(">I", f.read(4))[0]
                icc_name: Optional[str] = None
                has_merged: Optional[bool] = None
                if 0 < res_len <= 64 * 1024 * 1024:
                    res_data = f.read(res_len)
                    icc_name, has_merged = cls._parse_image_resources(res_data)
                elif res_len > 0:
                    f.seek(res_len, os.SEEK_CUR)

                if has_merged is None:
                    has_merged = True

                # 4. Layer & Mask Info
                lm_len_bytes = 8 if is_psb else 4
                raw_lm = f.read(lm_len_bytes)
                if len(raw_lm) < lm_len_bytes:
                    return cls._empty_report(is_psb, has_merged, icc_name, ["Flattened PSD (no layer section)."])
                lm_len = struct.unpack(">Q" if is_psb else ">I", raw_lm)[0]
                lm_start = f.tell()
                lm_end = min(file_size, lm_start + lm_len)

                raw_records: List[dict] = []
                parse_notes: List[str] = []

                if lm_len > 0:
                    li_len_raw = f.read(lm_len_bytes)
                    if len(li_len_raw) == lm_len_bytes:
                        li_len = struct.unpack(">Q" if is_psb else ">I", li_len_raw)[0]
                        if li_len > 0:
                            raw_records = cls._parse_layer_records(
                                f, is_psb, canvas_w, canvas_h, min(lm_end, f.tell() + li_len), parse_notes
                            )
                        else:
                            # 16/32-bit PSDs place layer info inside Lr16/Lr32 global blocks
                            gmask_raw = f.read(4)
                            if len(gmask_raw) == 4:
                                f.seek(struct.unpack(">I", gmask_raw)[0], os.SEEK_CUR)
                                raw_records = cls._scan_global_blocks(f, is_psb, canvas_w, canvas_h, lm_end, parse_notes)

                layers = cls._build_layer_tree(raw_records)
                all_fonts = sorted({fn for l in layers for fn in l.fonts})
                text_cnt = sum(1 for l in layers if l.kind == "Text")
                smart_cnt = sum(1 for l in layers if l.kind == "Smart Object")
                all_ctas = cls._analyze_all_ctas(Path(path).name, layers)
                title_ok, title_path = cls._check_live_title(expected_title, layers)
                missing_fonts = cls._check_required_fonts(applicable_rules, all_fonts)

                return PSDInspectionReport(
                    is_psb=is_psb,
                    has_merged_composite=has_merged,
                    icc_profile_name=icc_name,
                    total_layer_count=len(layers),
                    text_layer_count=text_cnt,
                    smart_object_count=smart_cnt,
                    all_fonts=all_fonts,
                    layers=layers,
                    all_ctas=all_ctas,
                    live_title_matched=title_ok,
                    matched_title_layer_path=title_path,
                    missing_required_fonts=missing_fonts,
                    parse_notes=parse_notes,
                )
        except Exception:
            return None

    @staticmethod
    def match_live_text(expected: str, report: PSDInspectionReport, phase: str, split_on_pipe: bool) -> Tuple[bool, Optional[str]]:
        clean = expected.strip()
        text_layers = [l for l in report.layers if l.kind == "Text" and l.text_content]
        if not clean or not text_layers:
            return False, None

        splitter = r"[\r\n|]+" if split_on_pipe else r"[\r\n]+"
        parts = [normalize_unicode_strict(p) for p in re.split(splitter, clean) if normalize_unicode_strict(p)]
        if not parts:
            return False, None
        joined = " ".join(parts)

        pool = text_layers
        if phase in ("PRE Only", "POST Only"):
            scoped = [l for l in text_layers if l.cta_phase == phase]
            if scoped:
                pool = scoped

        def _search(layers_pool: List[PSDLayerInfo]) -> Tuple[bool, Optional[str]]:
            for layer in layers_pool:
                norm = normalize_unicode_strict(layer.text_content or "")
                if joined in norm or all(p in norm for p in parts):
                    return True, layer.full_path
            combined = normalize_unicode_strict(" ".join(l.text_content or "" for l in layers_pool))
            if all(p in combined for p in parts):
                return True, f"{phase} Layer Group" if phase != "Any Phase" else "Combined PSD Text Layers"
            return False, None

        hit = _search(pool)
        if hit[0]:
            return hit
        if len(pool) != len(text_layers):
            return _search(text_layers)
        return False, None

    # MARK: - Internal Binary Parsing

    @classmethod
    def _parse_image_resources(cls, data: bytes) -> Tuple[Optional[str], Optional[bool]]:
        pos = 0
        n = len(data)
        icc_name = None
        merged_flag = None
        while pos + 12 <= n:
            sig = data[pos : pos + 4]
            if sig not in (b"8BIM", b"MeSa"):
                break
            pos += 4
            res_id = struct.unpack(">H", data[pos : pos + 2])[0]
            pos += 2
            name_len = data[pos]
            pos += (1 + name_len) if ((1 + name_len) % 2 == 0) else (2 + name_len)
            if pos + 4 > n:
                break
            size = struct.unpack(">I", data[pos : pos + 4])[0]
            pos += 4
            if pos + size > n:
                break
            if res_id == 1039:
                icc_name = cls._extract_icc_desc(data[pos : pos + size])
            elif res_id == 1057 and size >= 5:
                merged_flag = data[pos + 4] != 0
            pos += size + (size % 2)
        return icc_name, merged_flag

    @staticmethod
    def _extract_icc_desc(data: bytes) -> Optional[str]:
        if len(data) < 132:
            return None
        tag_count = struct.unpack(">I", data[128:132])[0]
        if tag_count <= 0 or tag_count >= 256 or 132 + tag_count * 12 > len(data):
            return None
        for i in range(tag_count):
            off = 132 + i * 12
            if data[off : off + 4] == b"desc":
                t_off, t_size = struct.unpack(">II", data[off + 4 : off + 12])
                if t_off + t_size > len(data) or t_size < 12:
                    continue
                t_sig = data[t_off : t_off + 4]
                if t_sig == b"desc":
                    slen = struct.unpack(">I", data[t_off + 8 : t_off + 12])[0]
                    if slen > 1 and t_off + 12 + slen <= len(data):
                        return data[t_off + 12 : t_off + 12 + slen - 1].decode("ascii", errors="ignore").strip("\x00 ")
                elif t_sig == b"mluc" and t_off + 28 <= len(data):
                    slen, soff = struct.unpack(">II", data[t_off + 20 : t_off + 28])
                    if slen > 0 and t_off + soff + slen <= len(data):
                        return data[t_off + soff : t_off + soff + slen].decode("utf-16-be", errors="ignore").strip("\x00 ")
        return None

    @classmethod
    def _scan_global_blocks(cls, f, is_psb: bool, cw: float, ch: float, section_end: int, notes: List[str]) -> List[dict]:
        while f.tell() + 12 <= section_end:
            hdr = f.read(8)
            if len(hdr) < 8 or hdr[:4] not in (b"8BIM", b"8B64"):
                break
            key = hdr[4:8]
            is64 = is_psb and (key in PSB_64BIT_KEYS)
            lraw = f.read(8 if is64 else 4)
            if len(lraw) < (8 if is64 else 4):
                break
            blen = struct.unpack(">Q" if is64 else ">I", lraw)[0]
            bstart = f.tell()
            padded = ((blen + 3) // 4) * 4
            if key in (b"Lr16", b"Lr32", b"Layr"):
                return cls._parse_layer_records(f, is_psb, cw, ch, min(section_end, bstart + blen), notes)
            f.seek(min(section_end, bstart + padded))
        return []

    @classmethod
    def _parse_layer_records(cls, f, is_psb: bool, cw: float, ch: float, limit: int, notes: List[str]) -> List[dict]:
        craw = f.read(2)
        if len(craw) < 2:
            return []
        layer_count = abs(struct.unpack(">h", craw)[0])
        if layer_count <= 0 or layer_count >= 5000:
            return []

        records: List[dict] = []
        for _ in range(layer_count):
            if f.tell() + 18 > limit:
                break
            geom = f.read(18)
            top, left, bottom, right, n_ch = struct.unpack(">iiiiH", geom)
            ch_bytes = n_ch * (10 if is_psb else 6)
            if f.tell() + ch_bytes > limit:
                break
            f.seek(ch_bytes, os.SEEK_CUR)
            meta = f.read(16)
            if len(meta) < 16:
                break
            flags = meta[10]
            is_visible = (flags & 0x02) == 0
            extra_len = struct.unpack(">I", meta[12:16])[0]
            if extra_len > 64 * 1024 * 1024 or f.tell() + extra_len > limit:
                notes.append(f"Stopped layer parse early (block size {extra_len}).")
                break
            extra = f.read(extra_len)

            bounds = None
            if cw > 0 and ch > 0 and right > left and bottom > top:
                bounds = NormRect(
                    x=max(0.0, min(1.0, left / cw)),
                    y=max(0.0, min(1.0, top / ch)),
                    width=max(0.0, min(1.0, (right - left) / cw)),
                    height=max(0.0, min(1.0, (bottom - top) / ch)),
                )
            records.append(cls._parse_extra_data(extra, is_psb, is_visible, bounds))
        return records

    @classmethod
    def _parse_extra_data(cls, data: bytes, is_psb: bool, is_visible: bool, bounds: Optional[NormRect]) -> dict:
        pos = 0
        n = len(data)
        if pos + 4 <= n:
            pos += 4 + struct.unpack(">I", data[pos : pos + 4])[0]
        if pos + 4 <= n:
            pos += 4 + struct.unpack(">I", data[pos : pos + 4])[0]

        layer_name = "Layer"
        if pos < n:
            nlen = data[pos]
            if pos + 1 + nlen <= n:
                layer_name = data[pos + 1 : pos + 1 + nlen].decode("mac_roman", errors="replace")
            pos += ((1 + nlen + 3) // 4) * 4

        unicode_name = None
        divider_type = None
        is_text = False
        is_smart = False
        is_adj = False
        text_content = None
        fonts: List[str] = []

        while pos + 12 <= n:
            sig = data[pos : pos + 4]
            if sig not in (b"8BIM", b"8B64"):
                break
            key = data[pos + 4 : pos + 8]
            pos += 8
            is64 = is_psb and (key in PSB_64BIT_KEYS)
            if is64:
                if pos + 8 > n:
                    break
                blen = min(struct.unpack(">Q", data[pos : pos + 8])[0], n)
                pos += 8
            else:
                if pos + 4 > n:
                    break
                blen = struct.unpack(">I", data[pos : pos + 4])[0]
                pos += 4
            if pos + blen > n:
                break
            payload = data[pos : pos + blen]

            if key == b"luni":
                u = cls._decode_ps_unicode(payload, 0)
                if u:
                    unicode_name = u
            elif key in (b"lsct", b"lsdk") and len(payload) >= 4:
                divider_type = struct.unpack(">I", payload[:4])[0]
            elif key == b"TySh":
                is_text = True
                t, fnts = cls._parse_tysh(payload)
                if t:
                    text_content = t
                fonts.extend(fnts)
            elif key in (b"SoLd", b"SoLE", b"PlLd"):
                is_smart = True
            elif key in ADJUSTMENT_KEYS:
                is_adj = True

            raw_next = pos + blen
            if raw_next + 4 <= n and data[raw_next : raw_next + 4] in (b"8BIM", b"8B64"):
                pos = raw_next
            elif raw_next + 5 <= n and data[raw_next + 1 : raw_next + 5] in (b"8BIM", b"8B64"):
                pos = raw_next + 1
            else:
                pad2 = raw_next + (blen % 2)
                pad4 = raw_next + ((4 - (blen % 4)) % 4)
                if pad2 + 4 <= n and data[pad2 : pad2 + 4] in (b"8BIM", b"8B64"):
                    pos = pad2
                elif pad4 + 4 <= n and data[pad4 : pad4 + 4] in (b"8BIM", b"8B64"):
                    pos = pad4
                else:
                    pos = pad2

        return {
            "name": (unicode_name or layer_name).strip("\x00"),
            "bounds": bounds,
            "is_visible": is_visible,
            "divider_type": divider_type,
            "is_text": is_text,
            "is_smart": is_smart,
            "is_adj": is_adj,
            "text_content": text_content,
            "fonts": sorted(set(fonts)),
        }

    @classmethod
    def _parse_tysh(cls, data: bytes) -> Tuple[Optional[str], List[str]]:
        text = None
        idx = data.find(b"Txt TEXT")
        if idx != -1:
            raw = cls._decode_ps_unicode(data, idx + 8)
            if raw:
                text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()

        fonts: List[str] = []
        eidx = data.find(b"EngineData")
        if eidx != -1:
            tidx = data.find(b"tdta", eidx, min(len(data), eidx + 24))
            if tidx != -1 and tidx + 8 <= len(data):
                tlen = struct.unpack(">I", data[tidx + 4 : tidx + 8])[0]
                payload = data[tidx + 8 : min(len(data), tidx + 8 + tlen)]
                fonts = cls._extract_engine_fonts(payload)
        return text, fonts

    @staticmethod
    def _extract_engine_fonts(data: bytes) -> List[str]:
        fs = data.find(b"/FontSet")
        start = fs + 8 if fs != -1 else 0
        end = min(len(data), start + 65536)
        cb = data.find(b"]", start, end)
        if cb != -1:
            end = cb + 1
        sl = data[start:end]
        cursor = 0
        found: List[str] = []
        while True:
            m = sl.find(b"/Name", cursor)
            if m == -1:
                break
            p = m + 5
            while p < len(sl) and sl[p] in (0x20, 0x09, 0x0A, 0x0D):
                p += 1
            if p >= len(sl) or sl[p] != 0x28:
                cursor = m + 5
                continue
            p += 1
            raw_bytes = bytearray()
            depth = 1
            while p < len(sl) and depth > 0:
                b = sl[p]
                if b == 0x5C and p + 1 < len(sl):
                    raw_bytes.append(sl[p + 1])
                    p += 2
                    continue
                if b == 0x28:
                    depth += 1
                    raw_bytes.append(b)
                elif b == 0x29:
                    depth -= 1
                    if depth > 0:
                        raw_bytes.append(b)
                else:
                    raw_bytes.append(b)
                p += 1

            if len(raw_bytes) >= 2 and raw_bytes[0] == 0xFE and raw_bytes[1] == 0xFF:
                name = bytes(raw_bytes[2:]).decode("utf-16-be", errors="ignore").strip("\x00 \r\n\t")
            else:
                name = bytes(raw_bytes).decode("utf-8", errors="ignore").strip("\x00 \r\n\t")
            if name and name not in found:
                found.append(name)
            cursor = p

        filtered = [f for f in found if f != "AdobeInvisFont"]
        return filtered if filtered else found

    @staticmethod
    def _decode_ps_unicode(data: bytes, offset: int) -> Optional[str]:
        if offset + 4 > len(data):
            return None
        cnt = struct.unpack(">I", data[offset : offset + 4])[0]
        if cnt <= 0 or cnt > 100_000:
            return None
        end = offset + 4 + cnt * 2
        if end > len(data):
            return None
        return data[offset + 4 : end].decode("utf-16-be", errors="ignore").rstrip("\x00")

    @staticmethod
    def _build_layer_tree(records: List[dict]) -> List[PSDLayerInfo]:
        stack: List[Tuple[str, bool]] = []
        result: List[PSDLayerInfo] = []
        for rec in reversed(records):
            div = rec["divider_type"]
            if div in (1, 2):
                parent_path = [g[0] for g in stack]
                eff = rec["is_visible"] and all(g[1] for g in stack)
                result.append(PSDLayerInfo(rec["name"], parent_path, "Group", rec["is_visible"], eff, bounds=rec["bounds"]))
                stack.append((rec["name"], rec["is_visible"]))
                continue
            elif div == 3:
                if stack:
                    stack.pop()
                continue

            kind = "Text" if rec["is_text"] else ("Smart Object" if rec["is_smart"] else ("Adjustment" if rec["is_adj"] else "Pixel"))
            parent_path = [g[0] for g in stack]
            eff = rec["is_visible"] and all(g[1] for g in stack)
            result.append(
                PSDLayerInfo(
                    name=rec["name"],
                    group_path=parent_path,
                    kind=kind,
                    is_visible=rec["is_visible"],
                    effective_visible=eff,
                    text_content=rec["text_content"],
                    fonts=rec["fonts"],
                    bounds=rec["bounds"],
                )
            )
        return result

    @staticmethod
    def _analyze_all_ctas(filename: str, layers: List[PSDLayerInfo]) -> PSDAllCTAsSummary:
        low_fn = filename.lower()
        fn_is_all = any(k in low_fn for k in ("allctas", "all_ctas", "all-ctas"))
        has_cta = any(l.kind == "Group" and "cta" in l.name.lower() for l in layers)

        def is_phase(name: str, target: str) -> bool:
            low = name.strip().lower()
            return low == target or target in re.split(r"[^a-z0-9]+", low)

        pre_grp = next((l for l in layers if l.kind == "Group" and is_phase(l.name, "pre")), None)
        post_grp = next((l for l in layers if l.kind == "Group" and is_phase(l.name, "post")), None)

        has_pre = pre_grp is not None or any(l.cta_phase == "PRE Only" for l in layers)
        has_post = post_grp is not None or any(l.cta_phase == "POST Only" for l in layers)
        is_all = fn_is_all or (has_pre and has_post)

        pre_txts = [l for l in layers if l.kind == "Text" and l.cta_phase == "PRE Only"]
        post_txts = [l for l in layers if l.kind == "Text" and l.cta_phase == "POST Only"]

        return PSDAllCTAsSummary(
            is_all_ctas=is_all,
            has_cta_group=has_cta,
            has_pre_group=has_pre,
            has_post_group=has_post,
            pre_group_visible=pre_grp.effective_visible if pre_grp else any(l.effective_visible for l in pre_txts),
            post_group_visible=post_grp.effective_visible if post_grp else any(l.effective_visible for l in post_txts),
            pre_texts=[l.text_content for l in pre_txts if l.text_content],
            post_texts=[l.text_content for l in post_txts if l.text_content],
            pre_fonts=sorted({fn for l in pre_txts for fn in l.fonts}),
            post_fonts=sorted({fn for l in post_txts for fn in l.fonts}),
        )

    @staticmethod
    def _check_live_title(expected_title: str, layers: List[PSDLayerInfo]) -> Tuple[Optional[bool], Optional[str]]:
        clean = expected_title.strip()
        text_layers = [l for l in layers if l.kind == "Text" and l.text_content]
        if not clean or not text_layers:
            return None, None
        lines = [normalize_unicode_strict(x) for x in clean.splitlines() if normalize_unicode_strict(x)]
        joined = " ".join(lines)
        for layer in text_layers:
            norm = normalize_unicode_strict(layer.text_content or "")
            if joined in norm or all(line in norm for line in lines):
                return True, layer.full_path
        combined = normalize_unicode_strict(" ".join(l.text_content or "" for l in text_layers))
        if all(line in combined for line in lines):
            return True, "Combined Live Text Layers"
        return False, None

    @staticmethod
    def _check_required_fonts(rules: List[SpecialInstructionRule], detected_fonts: List[str]) -> List[str]:
        if not detected_fonts:
            return []
        norm_det = [re.sub(r"[^a-z0-9]", "", f.lower()) for f in detected_fonts]
        missing: List[str] = []
        pat = re.compile(r"(?i)\b(?:the\s+)?font\s+([A-Z0-9][A-Za-z0-9\s\-_]{2,32}?)(?:\s+(?:should|must|is|for|in)\b|[.,;\n]|$)")
        seen = set()
        for rule in rules:
            if not rule.is_enabled or rule.scope == "AV / Video Scope":
                continue
            for m in pat.finditer(rule.full_text):
                cand = m.group(1).strip()
                if len(cand) >= 3 and cand.lower() not in seen:
                    seen.add(cand.lower())
                    norm_req = re.sub(r"[^a-z0-9]", "", cand.lower())
                    if not any(norm_req in d or d in norm_req for d in norm_det):
                        missing.append(cand)
        return missing

    @staticmethod
    def _empty_report(is_psb: bool, has_merged: bool, icc: Optional[str], notes: List[str]) -> PSDInspectionReport:
        return PSDInspectionReport(
            is_psb=is_psb,
            has_merged_composite=has_merged,
            icc_profile_name=icc,
            total_layer_count=0,
            text_layer_count=0,
            smart_object_count=0,
            all_fonts=[],
            layers=[],
            all_ctas=PSDAllCTAsSummary(False, False, False, False, False, False),
            live_title_matched=None,
            matched_title_layer_path=None,
            parse_notes=notes,
        )
