# -*- coding: utf-8 -*-
"""
machine_manager.py
=======================================================================
Module độc lập: Sơ đồ & Kiểm tra trùng giờ Mã máy (MA_MAY) theo từng ngày
- Giao diện thẻ trực quan tương tự Sơ đồ Giường (bed_manager.py).
- Tối ưu chống lag cho 30–50 tài khoản: @st.cache_data trên RAM + Lazy Render
  (chỉ vẽ lưới thẻ máy cho đúng 1 ngày đang chọn).
- Bắt trùng giờ thực hiện (NGAY_TH_YL -> NGAY_KQ) trên cùng 1 MA_MAY:
  + 🚨 2 BN khác nhau trùng giờ trên cùng 1 máy.
  + ⚠️ 1 BN tự trùng giờ trên cùng 1 máy (nhiều dịch vụ chồng chéo).
=======================================================================
"""

import os
import html
import pickle
import unicodedata
from io import BytesIO
from datetime import datetime, date, time as dt_time, timedelta

import pandas as pd
import streamlit as st

from checker import load_reference_data, is_co_lydo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MACHINE_DATA_DIR = os.path.join(BASE_DIR, "data_ref", "machine_module")
os.makedirs(MACHINE_DATA_DIR, exist_ok=True)
MACHINE_LATEST_FILE = os.path.join(MACHINE_DATA_DIR, "_machine_latest.pkl")


# ======================= TIỆN ÍCH CHUẨN HÓA =======================
def _clean_str(val):
    s = str(val or "").strip()
    return "" if s.lower() in ("nan", "none", "nat") else s


def _extract_birth_year(nam_sinh):
    s = _clean_str(nam_sinh)
    if s.endswith(".0"):
        s = s[:-2]
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits[:4] if len(digits) >= 4 else ""


def _parse_bhyt_datetime(val, is_end=False):
    s = _clean_str(val)
    if not s:
        return None
    if s.endswith(".0"):
        s = s[:-2]
    digits = "".join(ch for ch in s if ch.isdigit())
    try:
        if len(digits) >= 12 and s.isdigit():
            return datetime.strptime(digits[:12], "%Y%m%d%H%M")
        if len(digits) == 8 and s.isdigit():
            d = datetime.strptime(digits, "%Y%m%d").date()
            return datetime.combine(d, dt_time(23, 59) if is_end else dt_time(0, 0))
        dt = pd.to_datetime(s, dayfirst=True, errors="coerce")
        if pd.notna(dt):
            return dt.to_pydatetime()
    except Exception:
        return None
    return None


def _classify_machine_group(ma_may, ten_dv="", ma_nhom=""):
    """Phân nhóm máy trực quan theo mã nhóm / mã máy / tên dịch vụ."""
    m = _clean_str(ma_may).upper()
    dv = _clean_str(ten_dv).lower()
    nhom_std = _clean_str(ma_nhom).rstrip(".0") if _clean_str(ma_nhom).endswith(".0") else _clean_str(ma_nhom)
    if nhom_std == "1" or m.startswith(("XN", "SH.", "HH.", "NT.", "VS.")) or "xét nghiệm" in dv or "huyết học" in dv or "sinh hóa" in dv or "nước tiểu" in dv or "hba1c" in dv:
        return "🧪 Nhóm Máy Xét nghiệm (Nhóm 1)"
    if m.startswith("SA") or "siêu âm" in dv or "sieu am" in dv:
        return "🔊 Nhóm Máy Siêu âm"
    if m.startswith("CT") or "cắt lớp" in dv or "ct scanner" in dv or "clvt" in dv:
        return "🧲 Nhóm Máy CT / Cắt lớp"
    if m.startswith("XQ") or "x-quang" in dv or "x quang" in dv or "chụp x" in dv:
        return "☢️ Nhóm Máy X-Quang"
    if m.startswith("NS") or m.startswith("TMH.") or "nội soi" in dv or "noi soi" in dv:
        return "🔬 Nhóm Máy Nội soi"
    if m.startswith("DT") or m.startswith("ECG") or "điện tim" in dv or "điện tâm đồ" in dv or "điện não" in dv:
        return "📈 Nhóm Máy Điện tim / Thăm dò CN"
    return "🖥️ Nhóm Máy Khác / Thủ thuật"


def _get_overlap_window(s1, e1, s2, e2, win_start=None, win_end=None):
    """Khớp ĐK 3 checker.py: bắt cả trường hợp chạm mốc (o_th <= ngay_th <= o_kq)."""
    ov_s = max(s1, s2)
    ov_e = min(e1, e2)
    if win_start is not None:
        ov_s = max(ov_s, win_start)
    if win_end is not None:
        ov_e = min(ov_e, win_end)
    if ov_s <= ov_e:
        return ov_s, ov_e
    return None

_PAIR_PALETTE = [
    "#FEE2E2",  # đỏ nhạt
    "#FEF3C7",  # vàng nhạt
    "#E0E7FF",  # xanh dương nhạt
    "#FCE7F3",  # hồng nhạt
    "#CCFBF1",  # ngọc nhạt
    "#FFEDD5",  # cam nhạt
    "#F3E8FF",  # tím nhạt
]


def _merge_intervals(intervals):
    if not intervals:
        return []
    iv = sorted(intervals, key=lambda x: (x[0], x[1]))
    merged = [iv[0]]
    for s, e in iv[1:]:
        ls, le = merged[-1]
        if s <= le:
            merged[-1] = (ls, max(le, e))
        else:
            merged.append((s, e))
    return merged


def _suggest_machine_free_slots(rec, busy_intervals, day_start, day_end, default_dur=10, max_slots=2, op_start=None, op_end=None):
    """
    Tìm khoảng giờ trống gần nhất cho ca trùng máy (tránh lịch bận của Máy + Bệnh nhân + BS/KTV,
    có đệm 1 phút 2 đầu và nằm trong khung [NGAY_VAO / NGAY_YL, NGAY_RA]).
    """
    orig_s = rec["START_DT"]
    orig_e = rec["END_DT"]
    dur_mins = int((orig_e - orig_s).total_seconds() // 60)
    if dur_mins <= 0:
        dur_mins = default_dur

    vao_dt = rec.get("VAO_DT")
    ra_dt = rec.get("RA_DT")
    yl_dt = rec.get("YL_DT")
    if pd.isna(vao_dt):
        vao_dt = None
    if pd.isna(ra_dt):
        ra_dt = None
    if pd.isna(yl_dt):
        yl_dt = None

    def _find_in_window(w_s, w_e):
        if w_s + timedelta(minutes=dur_mins) > w_e:
            return []
        padded = []
        for bs, be in busy_intervals:
            ps = max(w_s, bs - timedelta(minutes=1))
            pe = min(w_e, be + timedelta(minutes=1))
            if ps <= pe:
                padded.append((ps, pe))
        merged = _merge_intervals(padded)
        gaps = []
        cur = w_s
        for bs, be in merged:
            if bs > cur:
                gaps.append((cur, bs))
            if be > cur:
                cur = be
        if cur < w_e:
            gaps.append((cur, w_e))
        dur_td = timedelta(minutes=dur_mins)
        cands = []
        for gs, ge in gaps:
            if ge - gs < dur_td:
                continue
            if orig_s <= gs:
                cand_s = gs
            elif orig_s + dur_td <= ge:
                cand_s = orig_s
            else:
                cand_s = ge - dur_td
            dist = abs((cand_s - orig_s).total_seconds())
            cands.append((dist, cand_s, cand_s + dur_td))
        cands.sort(key=lambda x: x[0])
        return cands[:max_slots]

    base_s = day_start
    if vao_dt is not None and vao_dt > base_s:
        base_s = vao_dt
    if yl_dt is not None and (yl_dt + timedelta(minutes=1)) > base_s:
        base_s = yl_dt + timedelta(minutes=1)

    base_e = day_end
    if ra_dt is not None and ra_dt < base_e:
        base_e = ra_dt

    if base_s + timedelta(minutes=dur_mins) > base_e:
        return "Không còn khung giờ trống hợp lệ"

    # Ưu tiên nằm trong đúng khung giờ hoạt động thực tế của Máy & BS trong ngày
    strict_s = max(base_s, op_start) if op_start is not None else base_s
    strict_e = min(base_e, op_end) if op_end is not None else base_e
    chosen_cands = _find_in_window(strict_s, strict_e)
    if chosen_cands:
        return " | ".join(f"{cs.strftime('%H:%M')}→{ce.strftime('%H:%M')}" for _, cs, ce in chosen_cands)

    fallback_cands = _find_in_window(base_s, base_e)
    if fallback_cands:
        return " | ".join(f"{cs.strftime('%H:%M')}→{ce.strftime('%H:%M')} (ngoài ca)" for _, cs, ce in fallback_cands)

    return "Không còn khoảng trống đủ thời lượng"



# ======================= LƯU / TẢI DỮ LIỆU MÁY =======================
def save_machine_dataset(df_mach, src_filename):
    payload = {
        "df_mach": df_mach,
        "src_filename": src_filename,
        "updated_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
    }
    tmp = MACHINE_LATEST_FILE + ".tmp"
    with open(tmp, "wb") as fh:
        pickle.dump(payload, fh)
    os.replace(tmp, MACHINE_LATEST_FILE)


@st.cache_data(show_spinner=False)
def _load_machine_dataset_cached(path, mtime):
    with open(path, "rb") as fh:
        return pickle.load(fh)


def load_machine_dataset():
    if not os.path.exists(MACHINE_LATEST_FILE):
        return None
    try:
        return _load_machine_dataset_cached(MACHINE_LATEST_FILE, os.path.getmtime(MACHINE_LATEST_FILE))
    except Exception:
        return None


# ======================= TRÍCH XUẤT DỮ LIỆU MÁY TỪ FILE GỐC =======================
def extract_machine_records(df_raw):
    if df_raw is None or df_raw.empty:
        return pd.DataFrame()

    df = df_raw.copy().fillna("")
    if "MA_MAY" not in df.columns:
        df["MA_MAY"] = ""
    df["MA_MAY_STD"] = df["MA_MAY"].map(_clean_str).str.upper()

    if "Id" not in df.columns:
        df["Id"] = df["ID"] if "ID" in df.columns else [str(i) for i in range(1, len(df) + 1)]
    for col in [
        "Id", "MA_LK", "MA_NHOM", "TYLE_TT", "TENBENHNHAN", "NAM_SINH", "GIOI_TINH",
        "MA_KHOA", "TEN_KHOA", "Khoa",
        "MA_DICH_VU", "TEN_DICH_VU", "NGUOI_THUC_HIEN",
        "NGAY_YL", "NGAY_TH_YL", "NGAY_KQ", "NGAY_VAO", "NGAY_RA",
    ]:
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].map(_clean_str)

    df["TEN_KHOA_STD"] = df["TEN_KHOA"].where(df["TEN_KHOA"] != "", df["Khoa"])
    df["TRANG_THAI_BN"] = df["NGAY_RA"].apply(lambda x: "Ra viện" if x else "Đang điều trị")

    # CHỈ lấy đúng Thời gian thực hiện (NGAY_TH_YL) và Thời gian kết thúc (NGAY_KQ).
    # Tuyệt đối KHÔNG fallback sang NGAY_YL (Thời gian chỉ định); ca chưa thực hiện / chưa có KQ sẽ bị bỏ qua.
    starts, ends = [], []
    for _, r in df.iterrows():
        st_dt = _parse_bhyt_datetime(r["NGAY_TH_YL"], is_end=False)
        kq_dt = _parse_bhyt_datetime(r["NGAY_KQ"], is_end=True)
        if st_dt is None or kq_dt is None:
            starts.append(None)
            ends.append(None)
            continue
        if kq_dt < st_dt:
            kq_dt = st_dt
        starts.append(st_dt)
        ends.append(kq_dt)

    df["START_DT"] = starts
    df["END_DT"] = ends
    df["YL_DT"] = [_parse_bhyt_datetime(v, is_end=False) for v in df["NGAY_YL"]]
    df["VAO_DT"] = [_parse_bhyt_datetime(v, is_end=False) for v in df["NGAY_VAO"]]
    df["RA_DT"] = [_parse_bhyt_datetime(v, is_end=True) for v in df["NGAY_RA"]]
    df["MISSING_KQ"] = False
    df["TYLE_TT_NUM"] = pd.to_numeric(df["TYLE_TT"], errors="coerce").fillna(100)
    df["MA_NHOM_STD"] = df["MA_NHOM"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    df = df[
        df["START_DT"].notna()
        & df["END_DT"].notna()
        & (df["TYLE_TT_NUM"] > 0)
        & (~df["MA_NHOM_STD"].isin(["10", "15"]))
    ].copy()
    df["NHOM_MAY"] = [
        _classify_machine_group(m, dv, mn) for m, dv, mn in zip(df["MA_MAY_STD"], df["TEN_DICH_VU"], df["MA_NHOM_STD"])
    ]
    return df.reset_index(drop=True)



def _norm_txt(val):
    s = unicodedata.normalize("NFD", _clean_str(val).lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.replace("đ", "d").split())


@st.cache_data(show_spinner=False)
def _load_exempt_dvkt_cached(ref_path, mtime):
    """
    Đọc danh sách DVKT được tích 'Không check trùng' từ file Danh mục tham chiếu (ref_path).
    Trả về tuple (exempt_codes_frozenset, exempt_names_frozenset).
    """
    exempt_codes = set()
    exempt_names = set()
    try:
        xl = pd.ExcelFile(ref_path)
        for sheet in xl.sheet_names:
            try:
                df_s = xl.parse(sheet, dtype=str).fillna("")
            except Exception:
                continue
            if df_s.empty:
                continue

            norm_cols = {c: _norm_txt(c) for c in df_s.columns}
            col_ma = next(
                (c for c, nc in norm_cols.items() if nc in ("ma_dich_vu", "ma dich vu", "ma_dv", "ma dv", "ma_dvkt", "ma dvkt", "ma")),
                None,
            )
            col_ten = next(
                (c for c, nc in norm_cols.items() if nc in ("ten_dich_vu", "ten dich vu", "ten_dv", "ten dv", "ten_dvkt", "ten dvkt", "ten")),
                None,
            )
            sheet_norm = _norm_txt(sheet)
            is_exempt_sheet = ("khong" in sheet_norm and "trung" in sheet_norm) or ("loai tru" in sheet_norm)

            # Tìm cột đánh dấu "không check trùng" / "loại trừ trùng"
            flag_cols = [
                c for c, nc in norm_cols.items()
                if ("khong" in nc and "trung" in nc)
                or ("bo qua" in nc and "trung" in nc)
                or ("loai tru" in nc)
                or ("ko check" in nc)
                or ("k check" in nc)
            ]

            if is_exempt_sheet:
                for _, r in df_s.iterrows():
                    if col_ma:
                        v = _clean_str(r[col_ma]).upper()
                        if v:
                            exempt_codes.add(v)
                    if col_ten:
                        v = _norm_txt(r[col_ten])
                        if v:
                            exempt_names.add(v)
            elif flag_cols:
                for _, r in df_s.iterrows():
                    flagged = False
                    for fc in flag_cols:
                        fv = _norm_txt(r[fc])
                        if fv and fv not in ("0", "khong", "k", "no", "false", "nan", "none"):
                            flagged = True
                            break
                    if flagged:
                        if col_ma:
                            v = _clean_str(r[col_ma]).upper()
                            if v:
                                exempt_codes.add(v)
                        if col_ten:
                            v = _norm_txt(r[col_ten])
                            if v:
                                exempt_names.add(v)
    except Exception:
        pass
    return frozenset(exempt_codes), frozenset(exempt_names)


def load_exempt_dvkt(ref_path):
    if not ref_path or not os.path.exists(ref_path):
        return frozenset(), frozenset()
    try:
        return _load_exempt_dvkt_cached(ref_path, os.path.getmtime(ref_path))
    except Exception:
        return frozenset(), frozenset()


@st.cache_data(show_spinner=False)
def _load_mach_catalogs_cached(ref_path, mtime):
    catalogs, _ = load_reference_data(ref_path)
    return catalogs


def _get_mach_catalogs(ref_path):
    if not ref_path or not os.path.exists(ref_path):
        return {}
    try:
        return _load_mach_catalogs_cached(ref_path, os.path.getmtime(ref_path))
    except Exception:
        return {}


# ======================= TÍNH SƠ ĐỒ MÁY CHO 1 NGÀY =======================
def build_machine_map_for_day(df_day, day_start, day_end, day_str="", exempt_codes=None, exempt_names=None, catalogs=None, df_day_global=None):
    catalogs = catalogs or {}
    dict_may = catalogs.get("dict_may", {})
    dict_may_upper = {str(k).strip().upper(): v for k, v in dict_may.items()}
    dict_dvkt_dung_may = catalogs.get("dict_dvkt_dung_may", {})
    dict_dvkt_lydo = catalogs.get("dict_dvkt_lydo", {})
    has_col_dung_may = catalogs.get("has_col_dung_may", False)

    def _is_require_machine(ma_dv):
        if has_col_dung_may:
            return is_co_lydo(dict_dvkt_dung_may.get(ma_dv, ""))
        return is_co_lydo(dict_dvkt_lydo.get(ma_dv, ""))

    group_map = {}  # nhom_may -> list of machine cards
    overlap_rows = []
    detail_rows = []
    dk5_portal_rows = []
    dk6_missing_rows = []

    if df_day.empty:
        return [], pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    # Tách các dòng trống MA_MAY để kiểm tra ĐK 6 (Thiếu mã máy theo Check_dùng máy = Có)
    df_no_mach = df_day[df_day["MA_MAY_STD"] == ""]
    if not df_no_mach.empty and (has_col_dung_may or dict_dvkt_lydo):
        for _, r in df_no_mach.iterrows():
            ma_dv = _clean_str(r.get("MA_DICH_VU", ""))
            if ma_dv and _is_require_machine(ma_dv):
                dk6_missing_rows.append({
                    "Ngày": day_str,
                    "Cảnh báo": "🚨 ĐK 6: Thiếu mã máy (Y/c dùng máy)",
                    "Khoa": r.get("TEN_KHOA_STD", "") or r.get("MA_KHOA", ""),
                    "Tên bệnh nhân": r.get("TENBENHNHAN", "") or f"BN {r.get('MA_LK', '')}",
                    "Mã DV": ma_dv,
                    "Tên dịch vụ": r.get("TEN_DICH_VU", ""),
                    "BS / KTV": r.get("NGUOI_THUC_HIEN", ""),
                    "Giờ thực hiện": f"{r['START_DT'].strftime('%H:%M')} → {r['END_DT'].strftime('%H:%M')}",
                    "Trạng thái": r.get("TRANG_THAI_BN", ""),
                })

    # Dựng lịch bận & khung giờ hoạt động TOÀN VIỆN trong ngày (không bị cắt bởi bộ lọc Nhóm máy / Khoa)
    df_global = df_day_global if (df_day_global is not None and not df_day_global.empty) else df_day
    pat_busy_map = {}
    doc_busy_map = {}
    doc_span_map = {}
    mach_busy_map = {}
    mach_span_map = {}

    for _, rr in df_global.iterrows():
        rid = str(rr.get("Id", "") or "")
        s_g, e_g = rr["START_DT"], rr["END_DT"]
        mn_g = str(rr.get("MA_NHOM_STD", "") or "")
        iv_item = (rid, s_g, e_g)

        pk = rr["MA_LK"] or rr["TENBENHNHAN"]
        if pk:
            pat_busy_map.setdefault(pk, []).append(iv_item)

        mm_g = _clean_str(rr.get("MA_MAY_STD", "")).upper()
        if mm_g:
            mach_busy_map.setdefault(mm_g, []).append(iv_item)
            if mm_g not in mach_span_map:
                mach_span_map[mm_g] = [s_g, e_g]
            else:
                if s_g < mach_span_map[mm_g][0]:
                    mach_span_map[mm_g][0] = s_g
                if e_g > mach_span_map[mm_g][1]:
                    mach_span_map[mm_g][1] = e_g

        for bs in [b.strip() for b in str(rr.get("NGUOI_THUC_HIEN", "")).split(";") if b.strip()]:
            if mn_g == "13":
                # Công khám chỉ cấm 2 mốc chính xác BĐ & KT
                doc_busy_map.setdefault(bs, []).append((rid, s_g, s_g))
                doc_busy_map.setdefault(bs, []).append((rid, e_g, e_g))
            else:
                doc_busy_map.setdefault(bs, []).append(iv_item)
            if bs not in doc_span_map:
                doc_span_map[bs] = [s_g, e_g]
            else:
                if s_g < doc_span_map[bs][0]:
                    doc_span_map[bs][0] = s_g
                if e_g > doc_span_map[bs][1]:
                    doc_span_map[bs][1] = e_g

    df_has_mach = df_day[df_day["MA_MAY_STD"] != ""]
    for ma_may, sub in df_has_mach.groupby("MA_MAY_STD", sort=True):
        sub_sorted = sub.sort_values(by=["START_DT", "END_DT", "MA_LK"], ascending=True)
        recs = []
        for _, r in sub_sorted.iterrows():
            rec = {
                "Id": str(r.get("Id", "") or ""),
                "MA_MAY": ma_may,
                "MA_NHOM": str(r.get("MA_NHOM_STD", "") or ""),
                "NHOM_MAY": r["NHOM_MAY"],
                "MA_LK": r["MA_LK"],
                "TENBENHNHAN": r["TENBENHNHAN"] or f"BN {r['MA_LK']}",
                "NAM_SINH": _extract_birth_year(r["NAM_SINH"]),
                "MA_KHOA": r["MA_KHOA"],
                "TEN_KHOA": r["TEN_KHOA_STD"] or r["MA_KHOA"],
                "MA_DICH_VU": r["MA_DICH_VU"],
                "TEN_DICH_VU": r["TEN_DICH_VU"],
                "NGUOI_THUC_HIEN": r["NGUOI_THUC_HIEN"],
                "TRANG_THAI_BN": r["TRANG_THAI_BN"],
                "START_DT": r["START_DT"],
                "END_DT": r["END_DT"],
                "YL_DT": r.get("YL_DT", None),
                "VAO_DT": r.get("VAO_DT", None),
                "RA_DT": r.get("RA_DT", None),
                "MISSING_KQ": bool(r["MISSING_KQ"]),
            }
            recs.append(rec)
            detail_rows.append({
                "Ngày": day_str,
                "Nhóm máy": rec["NHOM_MAY"],
                "Mã máy": ma_may,
                "Khoa": rec["TEN_KHOA"],
                "Mã LK": rec["MA_LK"],
                "Tên bệnh nhân": rec["TENBENHNHAN"],
                "Trạng thái": rec["TRANG_THAI_BN"],
                "Tên dịch vụ": rec["TEN_DICH_VU"],
                "Người thực hiện": rec["NGUOI_THUC_HIEN"],
                "Bắt đầu (NGAY_TH_YL)": rec["START_DT"].strftime("%d/%m/%Y %H:%M"),
                "Kết thúc (NGAY_KQ)": rec["END_DT"].strftime("%d/%m/%Y %H:%M") + (" (trống KQ)" if rec["MISSING_KQ"] else ""),
            })

        # Kiểm tra trùng giờ giữa các ca trên cùng 1 mã máy
        mach_overlaps = []
        seen_pairs = set()
        n_diff_bn = 0
        n_same_bn = 0

        # Loại trừ: (1) Nhóm 1 (Xét nghiệm) và (2) DVKT đã tích 'Không check trùng' trong Danh mục tham chiếu
        ex_codes = exempt_codes or frozenset()
        ex_names = exempt_names or frozenset()

        def _is_exempt_rec(r):
            # Chuẩn ĐK 3 trong checker.py: bỏ qua nhóm 1, 10, 13, trống và "Sắc thuốc thang"
            mn = _clean_str(r.get("MA_NHOM", ""))
            if mn in ("1", "10", "13", "") or "Nhóm 1" in r.get("NHOM_MAY", ""):
                return True
            dv_norm = _norm_txt(r.get("TEN_DICH_VU", ""))
            if dv_norm == "sac thuoc thang":
                return True
            if ex_codes and _clean_str(r.get("MA_DICH_VU", "")).upper() in ex_codes:
                return True
            if ex_names and dv_norm in ex_names:
                return True
            return False

        check_recs = [r for r in recs if not _is_exempt_rec(r)]
        is_nhom1_only = all(r.get("MA_NHOM") == "1" or "Nhóm 1" in r.get("NHOM_MAY", "") for r in recs) if recs else False
        is_exempt_only = (len(check_recs) == 0 and len(recs) > 0 and not is_nhom1_only)

        for i in range(len(check_recs)):
            for j in range(i + 1, len(check_recs)):
                r1, r2 = check_recs[i], check_recs[j]
                if r2["START_DT"] > r1["END_DT"]:
                    break  # Đã sắp theo START_DT tăng dần (bắt cả chạm mốc == giống ĐK 3)
                ov = _get_overlap_window(
                    r1["START_DT"], r1["END_DT"],
                    r2["START_DT"], r2["END_DT"],
                    day_start, day_end,
                )
                if ov:
                    k1 = r1["MA_LK"] or r1["TENBENHNHAN"]
                    k2 = r2["MA_LK"] or r2["TENBENHNHAN"]
                    is_same = (k1 == k2)
                    warn_lbl = "⚠️ 1 BN tự trùng giờ máy" if is_same else "🚨 2 BN trùng giờ máy"
                    pair_key = (ma_may, tuple(sorted([k1, k2])), ov[0], ov[1], r1["MA_DICH_VU"], r2["MA_DICH_VU"])
                    if pair_key not in seen_pairs:
                        seen_pairs.add(pair_key)
                        if is_same:
                            n_same_bn += 1
                        else:
                            n_diff_bn += 1
                        mins = int((ov[1] - ov[0]).total_seconds() // 60)
                        pair_idx = len(mach_overlaps) + 1
                        tid2 = r2["Id"]
                        busy_m = [
                            (bs, be) for oid, bs, be in mach_busy_map.get(ma_may.upper(), []) if oid != tid2
                        ]
                        op_s, op_e = mach_span_map.get(ma_may.upper(), [day_start, day_end])
                        pk2 = r2["MA_LK"] or r2["TENBENHNHAN"]
                        for oid, bs, be in pat_busy_map.get(pk2, []):
                            if oid != tid2:
                                busy_m.append((bs, be))
                        for bs_c in [b.strip() for b in r2["NGUOI_THUC_HIEN"].split(";") if b.strip()]:
                            for oid, bs, be in doc_busy_map.get(bs_c, []):
                                if oid != tid2:
                                    busy_m.append((bs, be))
                            if bs_c in doc_span_map:
                                d_s, d_e = doc_span_map[bs_c]
                                if d_s > op_s:
                                    op_s = d_s
                                if d_e < op_e:
                                    op_e = d_e
                        suggest_m = _suggest_machine_free_slots(
                            r2, busy_m, day_start, day_end, op_start=op_s, op_end=op_e
                        )
                        ov_row = {
                            "Ngày": day_str,
                            "Cặp": f"#{pair_idx}",
                            "Cảnh báo": warn_lbl,
                            "Nhóm máy": r1["NHOM_MAY"],
                            "Mã máy": ma_may,
                            "BN 1": r1["TENBENHNHAN"],
                            "DV 1": r1["TEN_DICH_VU"],
                            "Giờ BN 1": f"{r1['START_DT'].strftime('%H:%M')} → {r1['END_DT'].strftime('%H:%M')}",
                            "BS/KTV 1": r1["NGUOI_THUC_HIEN"],
                            "BN 2": r2["TENBENHNHAN"],
                            "DV 2": r2["TEN_DICH_VU"],
                            "Giờ BN 2": f"{r2['START_DT'].strftime('%H:%M')} → {r2['END_DT'].strftime('%H:%M')}",
                            "BS/KTV 2": r2["NGUOI_THUC_HIEN"],
                            "Khoảng trùng": f"{ov[0].strftime('%H:%M')} → {ov[1].strftime('%H:%M')}",
                            "Phút trùng": mins,
                            "💡 Gợi ý giờ sửa (BN 2)": suggest_m,
                            "_id1": r1["Id"],
                            "_id2": r2["Id"],
                        }
                        overlap_rows.append({k: v for k, v in ov_row.items() if not k.startswith("_")})
                        mach_overlaps.append(ov_row)

        nhom = recs[0]["NHOM_MAY"]
        unique_patients = len({r["MA_LK"] or r["TENBENHNHAN"] for r in recs})
        min_start = min(r["START_DT"] for r in recs)
        max_end = max(r["END_DT"] for r in recs)
        sample_dv = recs[0]["TEN_DICH_VU"]

        not_on_portal = bool(dict_may_upper) and (ma_may.upper() not in dict_may_upper)
        if not_on_portal:
            dk5_portal_rows.append({
                "Ngày": day_str,
                "Cảnh báo": "🚨 ĐK 5: Máy chưa có trên Cổng (data_tbyt)",
                "Nhóm máy": nhom,
                "Mã máy": ma_may,
                "Số ca sử dụng": len(recs),
                "Dịch vụ mẫu": sample_dv,
            })

        card = {
            "ma_may": ma_may,
            "nhom_may": nhom,
            "sample_dv": sample_dv,
            "n_cases": len(recs),
            "n_patients": unique_patients,
            "min_start": min_start,
            "max_end": max_end,
            "n_overlaps": len(mach_overlaps),
            "n_diff_bn": n_diff_bn,
            "n_same_bn": n_same_bn,
            "not_on_portal": not_on_portal,
            "status": "overlap" if (mach_overlaps or not_on_portal) else "ok",
            "is_nhom1": is_nhom1_only,
            "is_exempt": is_exempt_only,
            "records": recs,
            "overlaps": mach_overlaps,
        }
        group_map.setdefault(nhom, []).append(card)

    groups = []
    for nhom in sorted(group_map.keys()):
        cards = sorted(group_map[nhom], key=lambda x: (-x["n_overlaps"], x["ma_may"]))
        groups.append({
            "nhom_may": nhom,
            "total_machines": len(cards),
            "total_cases": sum(c["n_cases"] for c in cards),
            "overlap_machines": sum(1 for c in cards if c["n_overlaps"] > 0),
            "total_overlaps": sum(c["n_overlaps"] for c in cards),
            "machines": cards,
        })

    df_ov = pd.DataFrame(overlap_rows)
    if not df_ov.empty:
        df_ov["_prio"] = df_ov["Cảnh báo"].apply(lambda s: 0 if "2 BN" in str(s) else 1)
        df_ov = df_ov.sort_values(by=["_prio", "Mã máy", "Khoảng trùng"]).drop(columns=["_prio"]).reset_index(drop=True)

    return groups, pd.DataFrame(detail_rows), df_ov, pd.DataFrame(dk5_portal_rows), pd.DataFrame(dk6_missing_rows)


@st.cache_data(show_spinner=False)
def _compute_machine_daily_packs_cached(
    mach_mtime,
    ref_path,
    ref_mtime,
    tu_ngay_iso,
    den_ngay_iso,
    sel_nhom_tuple,
    sel_khoa_tuple,
):
    saved = load_machine_dataset()
    exempt_codes, exempt_names = load_exempt_dvkt(ref_path)
    catalogs = _get_mach_catalogs(ref_path)
    df_all = saved["df_mach"] if saved else pd.DataFrame()

    tu_ngay = date.fromisoformat(tu_ngay_iso)
    den_ngay = date.fromisoformat(den_ngay_iso)
    range_start = datetime.combine(tu_ngay, dt_time(0, 0, 0))
    range_end = datetime.combine(den_ngay, dt_time(23, 59, 59))
    total_days = (den_ngay - tu_ngay).days + 1

    if not df_all.empty:
        mask = (df_all["START_DT"] <= range_end) & (df_all["END_DT"] >= range_start)
        if sel_nhom_tuple:
            mask = mask & df_all["NHOM_MAY"].isin(sel_nhom_tuple)
        if sel_khoa_tuple:
            mask = mask & df_all["TEN_KHOA_STD"].isin(sel_khoa_tuple)
        df_flt = df_all[mask].copy()
    else:
        df_flt = pd.DataFrame()

    daily_packs = []
    all_ov_frames = []
    all_dk5_frames = []
    all_dk6_frames = []
    all_detail_frames = []
    all_summary_rows = []

    for offset in range(total_days):
        cur_d = tu_ngay + timedelta(days=offset)
        date_str = cur_d.strftime("%d/%m/%Y")
        d_start = datetime.combine(cur_d, dt_time(0, 0, 0))
        d_end = datetime.combine(cur_d, dt_time(23, 59, 59))

        if not df_flt.empty:
            df_day = df_flt[(df_flt["START_DT"] <= d_end) & (df_flt["END_DT"] >= d_start)]
        else:
            df_day = df_flt
        if not df_all.empty:
            df_day_global = df_all[(df_all["START_DT"] <= d_end) & (df_all["END_DT"] >= d_start)]
        else:
            df_day_global = df_day

        groups, day_detail, day_ov, day_dk5, day_dk6 = build_machine_map_for_day(
            df_day, d_start, d_end, day_str=date_str,
            exempt_codes=exempt_codes, exempt_names=exempt_names,
            catalogs=catalogs, df_day_global=df_day_global,
        )
        n_ov = len(day_ov)
        n_diff = int(day_ov["Cảnh báo"].str.contains("2 BN", na=False).sum()) if not day_ov.empty else 0
        n_same = n_ov - n_diff

        daily_packs.append({
            "cur_d": cur_d,
            "date_str": date_str,
            "groups": groups,
            "detail": day_detail,
            "ov": day_ov,
            "dk5": day_dk5,
            "dk6": day_dk6,
            "n_machines": sum(g["total_machines"] for g in groups),
            "n_cases": sum(g["total_cases"] for g in groups),
            "n_ov_machines": sum(g["overlap_machines"] for g in groups),
            "n_ov": n_ov,
            "n_diff": n_diff,
            "n_same": n_same,
        })

        if not day_ov.empty:
            all_ov_frames.append(day_ov)
        if not day_dk5.empty:
            all_dk5_frames.append(day_dk5)
        if not day_dk6.empty:
            all_dk6_frames.append(day_dk6)
        if not day_detail.empty:
            all_detail_frames.append(day_detail)
        for g in groups:
            all_summary_rows.append({
                "Ngày": date_str,
                "Nhóm máy": g["nhom_may"],
                "Số máy hoạt động": g["total_machines"],
                "Tổng số ca": g["total_cases"],
                "Số máy bị trùng": g["overlap_machines"],
                "Tổng cặp trùng": g["total_overlaps"],
            })

    df_all_ov = pd.concat(all_ov_frames, ignore_index=True) if all_ov_frames else pd.DataFrame()
    df_all_dk5 = pd.concat(all_dk5_frames, ignore_index=True) if all_dk5_frames else pd.DataFrame()
    df_all_dk6 = pd.concat(all_dk6_frames, ignore_index=True) if all_dk6_frames else pd.DataFrame()
    df_all_detail = pd.concat(all_detail_frames, ignore_index=True) if all_detail_frames else pd.DataFrame()
    df_all_summary = pd.DataFrame(all_summary_rows)
    return daily_packs, df_all_ov, df_all_dk5, df_all_dk6, df_all_detail, df_all_summary


def _build_machine_excel_bytes(df_summary, df_ov, df_detail, df_dk5=None, df_dk6=None):
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df_summary.to_excel(writer, sheet_name="TongHop_TheoNgay", index=False)
        df_ov.to_excel(writer, sheet_name="Trung_Gio_May_DK3", index=False)
        if df_dk5 is not None and not df_dk5.empty:
            df_dk5.to_excel(writer, sheet_name="May_Ngoai_Cong_DK5", index=False)
        if df_dk6 is not None and not df_dk6.empty:
            df_dk6.to_excel(writer, sheet_name="Thieu_Ma_May_DK6", index=False)
        df_detail.to_excel(writer, sheet_name="ChiTiet_May", index=False)
    buf.seek(0)
    return buf.getvalue()


# ======================= POPUP XEM CHI TIẾT 1 MÁY =======================
@st.dialog("Chi tiết hoạt động & Trùng giờ Máy", width="large")
def _show_machine_modal(card, day_str=""):
    st.markdown(
        f"""<div style="margin-top:-10px;margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid #E2E8F0;">
            <div style="font-size:17px;font-weight:700;color:#0F172A;">🖥️ {html.escape(card['ma_may'])} — {html.escape(card['nhom_may'])}</div>
            <div style="font-size:12.5px;color:#64748B;margin-top:2px;">Ngày {html.escape(day_str)} • {card['n_cases']} lượt thực hiện • {card['n_patients']} bệnh nhân • Hoạt động: {card['min_start'].strftime('%H:%M')} → {card['max_end'].strftime('%H:%M')}</div>
        </div>""",
        unsafe_allow_html=True,
    )

    id_to_pair_num = {}
    if card["overlaps"]:
        st.error(f"🚨 Phát hiện **{len(card['overlaps'])}** cặp trùng giờ trên máy **{card['ma_may']}** ngày **{day_str}**:")
        for p_i, ov in enumerate(card["overlaps"], start=1):
            for k_id in ("_id1", "_id2"):
                rid = ov.get(k_id)
                if rid and rid not in id_to_pair_num:
                    id_to_pair_num[rid] = p_i

        df_ov_m = pd.DataFrame(card["overlaps"]).drop(
            columns=["Ngày", "Nhóm máy", "Mã máy", "_id1", "_id2"], errors="ignore"
        )

        def _style_mach_ov(row):
            styles = [""] * len(row)
            for idx_c, col_n in enumerate(row.index):
                if col_n in ("Giờ BN 1", "Giờ BN 2", "Khoảng trùng"):
                    styles[idx_c] = "background-color: #FEE2E2; color: #B91C1C; font-weight: 700;"
                elif col_n.startswith("💡"):
                    styles[idx_c] = "background-color: #DCFCE7; color: #166534; font-weight: 700;"
            return styles

        st.dataframe(
            df_ov_m.style.apply(_style_mach_ov, axis=1),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.success(f"✅ Máy **{card['ma_may']}** hoạt động sạch, không có ca trùng giờ trong ngày {day_str}.")

    st.markdown("**📋 Toàn bộ lịch sử ca thực hiện trong ngày (đổ màu trùng theo cặp):**")
    rows = []
    row_pair_nums = []
    for idx, r in enumerate(card["records"], start=1):
        p_num = id_to_pair_num.get(r.get("Id", ""), 0)
        row_pair_nums.append(p_num)
        rows.append({
            "STT": idx,
            "Cặp lỗi": f"Cặp #{p_num}" if p_num else "",
            "Bắt đầu": r["START_DT"].strftime("%H:%M"),
            "Kết thúc": r["END_DT"].strftime("%H:%M") + (" (trống KQ)" if r["MISSING_KQ"] else ""),
            "Tên bệnh nhân": r["TENBENHNHAN"],
            "Khoa": r["TEN_KHOA"],
            "Tên dịch vụ": r["TEN_DICH_VU"],
            "BS / KTV": r["NGUOI_THUC_HIEN"],
            "Trạng thái": r["TRANG_THAI_BN"],
        })
    df_all_m = pd.DataFrame(rows)

    def _style_mach_pairs(df_in):
        mat = pd.DataFrame("", index=df_in.index, columns=df_in.columns)
        for r_idx, p_num in enumerate(row_pair_nums):
            if p_num > 0:
                bg = _PAIR_PALETTE[(p_num - 1) % len(_PAIR_PALETTE)]
                mat.iloc[r_idx, :] = f"background-color: {bg};"
                for c_name in ("Bắt đầu", "Kết thúc", "Cặp lỗi"):
                    if c_name in mat.columns:
                        mat.loc[r_idx, c_name] = f"background-color: {bg}; color: #B91C1C; font-weight: 700;"
        return mat

    st.dataframe(
        df_all_m.style.apply(_style_mach_pairs, axis=None),
        use_container_width=True,
        hide_index=True,
        height=340,
    )

    c_sp, c_close = st.columns([5, 1])
    with c_close:
        if st.button("Đóng", use_container_width=True, key=f"close_mach_{day_str}_{card['ma_may']}"):
            st.rerun()


# ======================= CSS & RENDER LƯỚI THẺ MÁY =======================
def _inject_machine_css():
    st.markdown(
        """
        <style>
        .mach-group-bar {
            background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px;
            padding: 9px 14px; margin: 10px 0 8px 0;
            display: flex; justify-content: space-between; align-items: center;
            flex-wrap: wrap; gap: 8px;
            box-shadow: 0 1px 2px rgba(15,23,42,.04);
        }
        .mach-group-title { font-size: 14px; font-weight: 700; color: #0F172A; }
        .mach-group-meta { font-size: 12px; color: #475569; display: flex; gap: 10px; flex-wrap: wrap; }
        .mach-card {
            border-radius: 8px; padding: 8px 10px; border: 1px solid;
            border-bottom-left-radius: 0; border-bottom-right-radius: 0; border-bottom: none;
            font-size: 12px; line-height: 1.38; min-height: 94px;
        }
        .mach-ok      { background: #EFF6FF; border-color: #93C5FD; color: #1E40AF; }
        .mach-overlap { background: #FEF2F2; border: 2px solid #DC2626; color: #991B1B; }
        .mach-top { display: flex; justify-content: space-between; align-items: center; font-weight: 700; margin-bottom: 4px; gap: 4px; }
        .mach-code { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .mach-badge { font-size: 10px; padding: 1px 6px; border-radius: 999px; font-weight: 700; white-space: nowrap; }
        .mbadge-ok      { background: #DBEAFE; color: #1D4ED8; }
        .mbadge-overlap { background: #DC2626; color: #FFFFFF; }
        .mach-sub { font-size: 10.5px; color: #64748B; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .mach-stat { font-size: 11.5px; font-weight: 600; color: #0F172A; margin-top: 3px; }
        .mach-warn { font-size: 10.5px; font-weight: 700; color: #B91C1C; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_machine_group(group, status_filter, search_kw, key_prefix="m", day_str=""):
    kw = search_kw.strip().lower()
    visible = []
    for c in group["machines"]:
        if status_filter == "🚨 Chỉ máy có trùng giờ" and c["n_overlaps"] == 0:
            continue
        if status_filter == "✅ Máy sạch (không trùng)" and c["n_overlaps"] > 0:
            continue
        if kw:
            hay = (
                f"{c['ma_may']} {c['sample_dv']} "
                + " ".join(f"{r['TENBENHNHAN']} {r['NGUOI_THUC_HIEN']} {r['TEN_DICH_VU']}" for r in c["records"])
            ).lower()
            if kw not in hay:
                continue
        visible.append(c)

    if not visible:
        return

    ov_badge_html = (
        f'<span style="color:#DC2626;background:#FEF2F2;padding:1px 6px;border-radius:5px;border:1px solid #FCA5A5;">'
        f'🚨 Máy trùng: <b>{group["overlap_machines"]}</b> ({group["total_overlaps"]} cặp)</span>'
        if group["overlap_machines"] > 0 else '<span style="color:#15803D;">✅ Không trùng</span>'
    )
    st.markdown(
        f"""<div class="mach-group-bar">
            <div class="mach-group-title">{html.escape(group['nhom_may'])}</div>
            <div class="mach-group-meta">
                <span>Số máy: <b>{group['total_machines']}</b></span>
                <span>Tổng ca: <b>{group['total_cases']:,}</b></span>{ov_badge_html}
            </div>
        </div>""",
        unsafe_allow_html=True,
    )

    n_cols = 5
    for i in range(0, len(visible), n_cols):
        row_cards = visible[i : i + n_cols]
        cols = st.columns(n_cols, gap="small")
        for col, c in zip(cols, row_cards):
            with col:
                if c["status"] == "overlap":
                    cls, bcls = "mach-overlap", "mbadge-overlap"
                    if c["n_overlaps"] > 0 and c.get("not_on_portal"):
                        lbl = f"TRÙNG ({c['n_overlaps']}) • NGOÀI CỔNG"
                    elif c.get("not_on_portal"):
                        lbl = "ĐK 5: NGOÀI CỔNG"
                    else:
                        lbl = f"TRÙNG ({c['n_overlaps']})"
                    warn_parts = []
                    if c.get("not_on_portal"):
                        warn_parts.append("Chưa có trên Cổng")
                    if c["n_diff_bn"] > 0:
                        warn_parts.append(f"{c['n_diff_bn']} cặp 2 BN")
                    if c["n_same_bn"] > 0:
                        warn_parts.append(f"{c['n_same_bn']} tự trùng")
                    warn_html = f"<div class='mach-warn'>🚨 {' • '.join(warn_parts)}</div>"
                else:
                    cls, bcls = "mach-ok", "mbadge-ok"
                    lbl = f"{c['n_cases']} ca"
                    if c.get("is_nhom1"):
                        warn_html = "<div class='mach-sub' style='color:#0284C7;font-weight:600;margin-top:3px;'>🧪 Nhóm 1 (không bắt trùng TG)</div>"
                    elif c.get("is_exempt"):
                        warn_html = "<div class='mach-sub' style='color:#0284C7;font-weight:600;margin-top:3px;'>🛡️ DVKT miễn check trùng</div>"
                    else:
                        warn_html = "<div class='mach-sub' style='color:#15803D;font-weight:600;margin-top:3px;'>✅ Không trùng giờ</div>"

                time_span = f"{c['min_start'].strftime('%H:%M')} → {c['max_end'].strftime('%H:%M')}"
                st.markdown(
                    f"<div class='mach-card {cls}'>"
                    f"  <div class='mach-top'><span class='mach-code' title='{html.escape(c['ma_may'])}'>{html.escape(c['ma_may'])}</span>"
                    f"  <span class='mach-badge {bcls}'>{lbl}</span></div>"
                    f"  <div class='mach-sub' title='{html.escape(c['sample_dv'])}'>{html.escape(c['sample_dv'])}</div>"
                    f"  <div class='mach-stat'>{c['n_cases']} ca • {c['n_patients']} BN • {time_span}</div>"
                    f"  {warn_html}"
                    f"</div>",
                    unsafe_allow_html=True,
                )
                if st.button(
                    f"👁️ Xem ({c['n_cases']} ca)",
                    key=f"btn_{key_prefix}_{c['ma_may']}",
                    use_container_width=True,
                ):
                    _show_machine_modal(c, day_str=day_str)


# ======================= TRANG CHÍNH: SƠ ĐỒ MÁY =======================
def page_machine_management(ref_path=None, render_kpi_fn=None):
    _inject_machine_css()
    st.markdown(
        "<div class='section-title'>🖥️ Sơ đồ & Kiểm tra trùng giờ Mã máy theo từng ngày (MA_MAY • NGAY_TH_YL → NGAY_KQ)</div>",
        unsafe_allow_html=True,
    )

    saved = load_machine_dataset()
    df_all = saved["df_mach"] if saved else pd.DataFrame()

    if df_all.empty:
        st.info(
            "ℹ️ Chưa có dữ liệu Mã máy (`MA_MAY`). Hãy bấm **🚀 Quét lỗi & Nạp Giường** ở Sidebar để hệ thống tự trích xuất dữ liệu máy."
        )
        return

    min_d = df_all["START_DT"].min().date()
    max_d = df_all["END_DT"].max().date()
    nhom_opts = sorted(df_all["NHOM_MAY"].dropna().unique().tolist())
    khoa_opts = sorted([k for k in df_all["TEN_KHOA_STD"].dropna().unique().tolist() if k])

    if "mach_applied_filter" not in st.session_state:
        default_tu = max(min_d, max_d - timedelta(days=6)) if max_d >= min_d else min_d
        st.session_state["mach_applied_filter"] = {
            "tu_ngay": default_tu,
            "den_ngay": max_d,
            "sel_nhom": [],
            "sel_khoa": [],
            "status_filter": "🚨 Chỉ máy có trùng giờ",
            "search_kw": "",
        }
    flt = st.session_state["mach_applied_filter"]

    with st.form("mach_search_form", clear_on_submit=False):
        c1, c2, c3, c4, c5, c6 = st.columns([1.0, 1.0, 1.5, 1.4, 1.3, 0.85], gap="small", vertical_alignment="bottom")
        with c1:
            in_tu = st.date_input("Từ ngày", value=flt["tu_ngay"], format="DD/MM/YYYY")
        with c2:
            in_den = st.date_input("Đến ngày", value=flt["den_ngay"], format="DD/MM/YYYY")
        with c3:
            in_nhom = st.multiselect("Nhóm máy", options=nhom_opts, default=[x for x in flt["sel_nhom"] if x in nhom_opts], placeholder="Tất cả nhóm máy...")
        with c4:
            in_khoa = st.multiselect("Khoa", options=khoa_opts, default=[x for x in flt["sel_khoa"] if x in khoa_opts], placeholder="Tất cả khoa...")
        with c5:
            st_opts = ["Tất cả", "🚨 Chỉ máy có trùng giờ", "✅ Máy sạch (không trùng)"]
            in_st = st.selectbox("Trạng thái máy", options=st_opts, index=st_opts.index(flt["status_filter"]) if flt["status_filter"] in st_opts else 0)
        with c6:
            submitted = st.form_submit_button("🔍 Lọc", type="primary", use_container_width=True)

        in_kw = st.text_input("Tìm nhanh", value=flt["search_kw"], placeholder="🔎 Tìm Mã máy, Tên BN, Tên BS/KTV, Dịch vụ...", label_visibility="collapsed")

        if submitted:
            st.session_state["mach_applied_filter"] = {
                "tu_ngay": in_tu,
                "den_ngay": in_den,
                "sel_nhom": in_nhom,
                "sel_khoa": in_khoa,
                "status_filter": in_st,
                "search_kw": in_kw,
            }
            flt = st.session_state["mach_applied_filter"]

    tu_ngay, den_ngay = flt["tu_ngay"], flt["den_ngay"]
    if tu_ngay > den_ngay:
        st.error("⚠️ 'Từ ngày' phải nhỏ hơn hoặc bằng 'Đến ngày'.")
        return

    total_days = (den_ngay - tu_ngay).days + 1
    if total_days > 62:
        st.warning(f"⚠️ Khoảng thời gian dài **{total_days} ngày** (tối đa 62 ngày/lần). Vui lòng thu hẹp lại.")
        return

    mach_mtime = os.path.getmtime(MACHINE_LATEST_FILE) if os.path.exists(MACHINE_LATEST_FILE) else 0.0
    ref_mtime = os.path.getmtime(ref_path) if (ref_path and os.path.exists(ref_path)) else 0.0
    daily_packs, df_all_ov, df_all_dk5, df_all_dk6, df_all_detail, df_all_summary = _compute_machine_daily_packs_cached(
        mach_mtime,
        ref_path,
        ref_mtime,
        tu_ngay.isoformat(),
        den_ngay.isoformat(),
        tuple(sorted(flt["sel_nhom"])),
        tuple(sorted(flt["sel_khoa"])),
    )

    days_with_ov = sum(1 for p in daily_packs if p["n_ov"] > 0)
    total_ov = len(df_all_ov)
    total_diff = sum(p["n_diff"] for p in daily_packs)
    total_cases = sum(p["n_cases"] for p in daily_packs)

    total_dk5 = len(df_all_dk5)
    total_dk6 = len(df_all_dk6)
    kpi_items = [
        ("Số ngày xem", f"{total_days:,}", "#1565C0"),
        ("Tổng lượt dùng máy", f"{total_cases:,}", "#0288D1"),
        ("ĐK 3: Trùng giờ máy", f"{total_ov:,}", "#C62828" if total_ov else "#15803D"),
        ("ĐK 5: Máy ngoài Cổng", f"{total_dk5:,}", "#7B1FA2" if total_dk5 else "#64748B"),
        ("ĐK 6: Thiếu mã máy", f"{total_dk6:,}", "#00796B" if total_dk6 else "#64748B"),
    ]
    if render_kpi_fn:
        render_kpi_fn(kpi_items)
    else:
        cols = st.columns(len(kpi_items))
        for col, (lbl, val, _) in zip(cols, kpi_items):
            col.metric(lbl, val)

    tab_daily, tab_ov, tab_tbl = st.tabs([
        "📅 Sơ đồ máy theo từng ngày (Mở chi tiết)",
        f"⚠️ Tổng hợp trùng giờ máy ({total_ov})",
        "📋 Danh sách chi tiết theo ngày",
    ])

    with tab_daily:
        c_chk, c_hint = st.columns([1.4, 2.6], vertical_alignment="center")
        with c_chk:
            only_conflict_days = st.checkbox("Chỉ hiện những ngày có trùng giờ máy", value=True, key="mach_only_conflict_days")
        with c_hint:
            st.caption("⚡ Chế độ chống lag: chọn 1 ngày bên dưới để vẽ lưới thẻ máy (đối chiếu trực tiếp với tab XML3 cũ).")

        filtered_packs = [p for p in daily_packs if not (only_conflict_days and p["n_ov"] == 0)]
        if not filtered_packs:
            st.success("✅ Không có ngày nào bị trùng giờ máy trong khoảng thời gian đã chọn.")
        else:
            day_options = []
            pack_by_lbl = {}
            ov_rows = []
            for p in filtered_packs:
                st_txt = (
                    f"🚨 {p['n_ov']} cặp trùng ({p['n_ov_machines']} máy)"
                    if p["n_ov"] > 0 else "✅ Không trùng"
                )
                opt_lbl = f"{p['date_str']}  |  {st_txt}  |  {p['n_machines']} máy • {p['n_cases']:,} ca"
                day_options.append(opt_lbl)
                pack_by_lbl[opt_lbl] = p
                ov_rows.append({
                    "Ngày": p["date_str"],
                    "Trạng thái": st_txt,
                    "Số máy hoạt động": p["n_machines"],
                    "Tổng số ca": p["n_cases"],
                    "Số máy bị trùng": p["n_ov_machines"],
                    "Tổng cặp trùng": p["n_ov"],
                })

            if len(filtered_packs) > 1:
                with st.expander(f"📊 Bảng tổng quan nhanh {len(filtered_packs)} ngày (nhấn để mở/thu gọn)", expanded=False):
                    st.dataframe(pd.DataFrame(ov_rows), use_container_width=True, hide_index=True)

            default_idx = len(day_options) - 1
            prev_d = st.session_state.get("mach_selected_day")
            if prev_d:
                for i_o, lbl in enumerate(day_options):
                    if lbl.startswith(prev_d):
                        default_idx = i_o
                        break

            chosen_lbl = st.selectbox("📅 Chọn ngày cần xem sơ đồ máy:", options=day_options, index=default_idx, key="mach_day_selector")
            pack = pack_by_lbl[chosen_lbl]
            st.session_state["mach_selected_day"] = pack["date_str"]

            if not pack["dk5"].empty:
                st.error(f"🚨 **ĐK 5 — Máy chưa có trên Cổng (data_tbyt) ngày {pack['date_str']} ({len(pack['dk5'])} máy):**")
                st.dataframe(pack["dk5"], use_container_width=True, hide_index=True)
            if not pack["dk6"].empty:
                st.error(f"🚨 **ĐK 6 — Dịch vụ bắt buộc dùng máy nhưng THIẾU MÃ MÁY ngày {pack['date_str']} ({len(pack['dk6'])} ca):**")
                st.dataframe(pack["dk6"], use_container_width=True, hide_index=True)
            if not pack["ov"].empty:
                st.error(f"🚨 **ĐK 3 — Danh sách trùng giờ máy ngày {pack['date_str']} ({len(pack['ov'])} cặp):**")
                st.dataframe(pack["ov"], use_container_width=True, hide_index=True)

            for g in pack["groups"]:
                _render_machine_group(
                    g,
                    flt["status_filter"],
                    flt["search_kw"],
                    key_prefix=f"m_{pack['cur_d'].strftime('%Y%m%d')}",
                    day_str=pack["date_str"],
                )

            if not pack["detail"].empty:
                day_sum = pd.DataFrame([
                    {
                        "Ngày": pack["date_str"],
                        "Nhóm máy": g["nhom_may"],
                        "Số máy": g["total_machines"],
                        "Tổng ca": g["total_cases"],
                        "Máy trùng": g["overlap_machines"],
                        "Cặp trùng": g["total_overlaps"],
                    }
                    for g in pack["groups"]
                ])
                st.download_button(
                    f"⬇️ Tải Excel chi tiết máy ngày {pack['date_str']}",
                    data=_build_machine_excel_bytes(day_sum, pack["ov"], pack["detail"], pack["dk5"], pack["dk6"]),
                    file_name=f"May_{pack['cur_d'].strftime('%Y%m%d')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=f"dl_mach_day_{pack['cur_d'].strftime('%Y%m%d')}",
                )

    with tab_ov:
        if df_all_ov.empty:
            st.success(f"✅ Không phát hiện ca trùng giờ máy nào từ **{tu_ngay.strftime('%d/%m/%Y')}** đến **{den_ngay.strftime('%d/%m/%Y')}**.")
        else:
            st.error(f"⚠️ Phát hiện **{total_ov:,}** cặp trùng giờ máy (trong đó **{total_diff:,}** cặp 2 BN khác nhau):")
            st.dataframe(df_all_ov, use_container_width=True, hide_index=True, height=480)

    with tab_tbl:
        if df_all_detail.empty:
            st.info("Không có lượt sử dụng máy trong khoảng thời gian đã chọn.")
        else:
            st.dataframe(df_all_detail, use_container_width=True, hide_index=True, height=480)
            st.download_button(
                "⬇️ Xuất Excel báo cáo máy theo ngày",
                data=_build_machine_excel_bytes(df_all_summary, df_all_ov, df_all_detail, df_all_dk5, df_all_dk6),
                file_name=f"BaoCao_May_{tu_ngay.strftime('%Y%m%d')}_{den_ngay.strftime('%Y%m%d')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
