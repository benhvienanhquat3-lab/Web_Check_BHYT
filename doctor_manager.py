# -*- coding: utf-8 -*-
"""
doctor_manager.py
=======================================================================
Module độc lập: Sơ đồ & Kiểm tra trùng giờ Bác sĩ / KTV (NGUOI_THUC_HIEN)
theo từng ngày — khớp 100% logic ĐK 1, ĐK 2, ĐK 4 của checker.py:
- ĐK 1: Trùng mốc giờ (TH=TH, KQ=TH, TH=KQ, KQ=KQ), bỏ qua MA_NHOM = 1 / trống.
- ĐK 2: Công khám (MA_NHOM = 13) nằm trong khoảng giờ CLS/TT (bỏ qua 1, 10, 13, trống).
- ĐK 4: Trùng khoảng giờ CLS/TT (bỏ qua 1, 10, 13, trống), chỉ bắt khi cả 2 DVKT
  có cột `check trùng khoảng = Có` trong `data_dvkt` (nếu có file tham chiếu).
- Giao diện thẻ trực quan gom theo Khoa, tối ưu chống lag (@st.cache_data + Lazy Render).
=======================================================================
"""

import os
import html
import pickle
from io import BytesIO
from datetime import datetime, date, time as dt_time, timedelta

import pandas as pd
import streamlit as st

from checker import load_reference_data, is_co_lydo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOC_DATA_DIR = os.path.join(BASE_DIR, "data_ref", "doctor_module")
os.makedirs(DOC_DATA_DIR, exist_ok=True)
DOC_LATEST_FILE = os.path.join(DOC_DATA_DIR, "_doctor_latest.pkl")


# ======================= TIỆN ÍCH CHUẨN HÓA =======================
def _clean_str(val):
    s = str(val or "").strip()
    return "" if s.lower() in ("nan", "none", "nat") else s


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



def _norm_d8(dt_obj):
    return dt_obj.strftime("%Y%m%d") if dt_obj is not None else ""


def _fmt_d8(d8):
    return f"{d8[6:8]}/{d8[4:6]}/{d8[0:4]}" if len(d8) == 8 else d8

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


def _suggest_free_slots(rec, busy_intervals, day_start, day_end, default_dur=10, max_slots=2, op_start=None, op_end=None):
    """
    Tìm tối đa `max_slots` khoảng giờ trống gần nhất trong ngày cho ca `rec`,
    tránh toàn bộ lịch bận của BS + BN + Máy (kèm đệm 1 phút để không chạm ĐK 1)
    và nằm trong khung [NGAY_VAO / NGAY_YL, NGAY_RA].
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

    # Ưu tiên tìm trong đúng khung giờ hoạt động thực tế của BS & Máy trong ngày
    strict_s = max(base_s, op_start) if op_start is not None else base_s
    strict_e = min(base_e, op_end) if op_end is not None else base_e
    chosen_cands = _find_in_window(strict_s, strict_e)
    if chosen_cands:
        return " | ".join(f"{cs.strftime('%H:%M')}→{ce.strftime('%H:%M')}" for _, cs, ce in chosen_cands)

    # Nếu khung ca đã kín, mở rộng ra cả ngày (vẫn giữ chặt NGAY_VAO/NGAY_YL/NGAY_RA & lịch bận toàn viện)
    fallback_cands = _find_in_window(base_s, base_e)
    if fallback_cands:
        return " | ".join(f"{cs.strftime('%H:%M')}→{ce.strftime('%H:%M')} (ngoài ca)" for _, cs, ce in fallback_cands)

    return "Không còn khoảng trống đủ thời lượng"


def _suggest_exam_point_slots(rec, all_bs_recs, bed_recs, day_start, day_end, max_options=2, op_start=None, op_end=None):
    """
    Gợi ý sửa giờ RIÊNG cho Công khám (MA_NHOM = 13):
    - Công khám KHÔNG tính trùng khoảng với Công khám khác, chỉ tính:
      (1) Không trùng chính xác mốc BĐ/KT của bất kỳ DV khác cùng BS (trừ nhóm 1, 10) [ĐK 1].
      (2) Không rơi vào trong khoảng [BĐ, KT] của dịch vụ CLS/TT (nhóm khác 1, 10, 13, 15) cùng BS [ĐK 2].
    - Chỉ nhích đúng mốc giờ (Bắt đầu hoặc Kết thúc) bị trùng ra tối thiểu 1 phút.
    """
    orig_s = rec["START_DT"]
    orig_e = rec["END_DT"]
    tid = rec["Id"]

    vao_dt = rec.get("VAO_DT")
    ra_dt = rec.get("RA_DT")
    yl_dt = rec.get("YL_DT")
    if pd.isna(vao_dt):
        vao_dt = None
    if pd.isna(ra_dt):
        ra_dt = None
    if pd.isna(yl_dt):
        yl_dt = None

    win_s = day_start
    if vao_dt is not None and vao_dt > win_s:
        win_s = vao_dt
    if yl_dt is not None and (yl_dt + timedelta(minutes=1)) > win_s:
        win_s = yl_dt + timedelta(minutes=1)
    if op_start is not None and op_start > win_s:
        win_s = op_start

    win_e = day_end
    if ra_dt is not None and ra_dt < win_e:
        win_e = ra_dt
    if op_end is not None and op_end < win_e:
        win_e = op_end

    # Xây dựng tập mốc/khoảng cấm cho 1 điểm thời gian t của Công khám
    forbidden_intervals = []  # (s, e) của CLS/TT cùng BS (ĐK 2)
    forbidden_points = set()  # các mốc chính xác của Công khám khác, Giường, CLS/TT (ĐK 1)

    for x in all_bs_recs:
        if x["Id"] == tid:
            continue
        mn = x.get("MA_NHOM", "")
        if mn in ("1", "10", ""):
            continue
        forbidden_points.add(x["START_DT"])
        forbidden_points.add(x["END_DT"])
        if mn not in ("13", "15"):
            forbidden_intervals.append((x["START_DT"], x["END_DT"]))

    for br in bed_recs:
        if br["Id"] == tid:
            continue
        forbidden_points.add(br["START_DT"])
        forbidden_points.add(br["END_DT"])

    def _is_forbidden(t):
        if t in forbidden_points:
            return True
        for fs, fe in forbidden_intervals:
            if fs <= t <= fe:
                return True
        return False

    def _find_nearest_valid(orig_t, low_t, high_t, limit=2):
        if low_t > high_t:
            return []
        found = []
        # Thử nhích từng phút một: +1, -1, +2, -2... (tối đa ±180 phút)
        for step in range(1, 181):
            for delta in (step, -step):
                cand = orig_t + timedelta(minutes=delta)
                if low_t <= cand <= high_t and not _is_forbidden(cand):
                    found.append((abs(delta), cand))
                    if len(found) >= limit * 2:
                        break
            if len(found) >= limit * 2:
                break
        found.sort(key=lambda x: (x[0], x[1]))
        res = []
        for _, ct in found:
            if ct not in res:
                res.append(ct)
            if len(res) >= limit:
                break
        return res

    bad_s = _is_forbidden(orig_s) or (orig_s < win_s)
    bad_e = _is_forbidden(orig_e) or (orig_e > win_e) or (orig_e <= orig_s)

    if bad_s and not bad_e:
        cands = _find_nearest_valid(orig_s, win_s, min(win_e, orig_e - timedelta(minutes=1)), limit=max_options)
        if cands:
            return " | ".join(f"{cs.strftime('%H:%M')}→{orig_e.strftime('%H:%M')} (nhích BĐ)" for cs in cands)
    elif bad_e and not bad_s:
        cands = _find_nearest_valid(orig_e, max(win_s, orig_s + timedelta(minutes=1)), win_e, limit=max_options)
        if cands:
            return " | ".join(f"{orig_s.strftime('%H:%M')}→{ce.strftime('%H:%M')} (nhích KT)" for ce in cands)
    else:
        cands_s = _find_nearest_valid(orig_s, win_s, win_e - timedelta(minutes=1), limit=max_options)
        options = []
        for cs in cands_s:
            cands_e = _find_nearest_valid(orig_e, cs + timedelta(minutes=1), win_e, limit=1)
            if cands_e:
                options.append(f"{cs.strftime('%H:%M')}→{cands_e[0].strftime('%H:%M')} (nhích BĐ&KT)")
        if options:
            return " | ".join(options[:max_options])

    return "Không còn mốc giờ trống hợp lệ"




# ======================= LƯU / TẢI DỮ LIỆU BÁC SĨ =======================
def save_doctor_dataset(df_doc, src_filename):
    payload = {
        "df_doc": df_doc,
        "src_filename": src_filename,
        "updated_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
    }
    tmp = DOC_LATEST_FILE + ".tmp"
    with open(tmp, "wb") as fh:
        pickle.dump(payload, fh)
    os.replace(tmp, DOC_LATEST_FILE)


@st.cache_data(show_spinner=False)
def _load_doctor_dataset_cached(path, mtime):
    with open(path, "rb") as fh:
        return pickle.load(fh)


def load_doctor_dataset():
    if not os.path.exists(DOC_LATEST_FILE):
        return None
    try:
        return _load_doctor_dataset_cached(DOC_LATEST_FILE, os.path.getmtime(DOC_LATEST_FILE))
    except Exception:
        return None


@st.cache_data(show_spinner=False)
def _load_doc_catalogs_cached(ref_path, mtime):
    catalogs, _ = load_reference_data(ref_path)
    return catalogs


def _get_doc_catalogs(ref_path):
    if not ref_path or not os.path.exists(ref_path):
        return {}
    try:
        return _load_doc_catalogs_cached(ref_path, os.path.getmtime(ref_path))
    except Exception:
        return {}


# ======================= TRÍCH XUẤT DỮ LIỆU BÁC SĨ TỪ FILE GỐC =======================
def extract_doctor_records(df_raw):
    if df_raw is None or df_raw.empty or "NGUOI_THUC_HIEN" not in df_raw.columns:
        return pd.DataFrame()

    df = df_raw.copy().fillna("")
    if "Id" not in df.columns:
        if "ID" in df.columns:
            df["Id"] = df["ID"]
        else:
            df["Id"] = [str(i) for i in range(1, len(df) + 1)]

    for col in [
        "Id", "MA_LK", "MA_NHOM", "TYLE_TT", "TENBENHNHAN",
        "MA_KHOA", "TEN_KHOA", "Khoa",
        "MA_DICH_VU", "TEN_DICH_VU", "NGUOI_THUC_HIEN", "MA_BAC_SI", "MA_MAY",
        "NGAY_YL", "NGAY_TH_YL", "NGAY_KQ", "NGAY_VAO", "NGAY_RA",
    ]:
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].map(_clean_str)

    df["TYLE_TT_NUM"] = pd.to_numeric(df["TYLE_TT"], errors="coerce").fillna(100)
    df["MA_NHOM_STD"] = df["MA_NHOM"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    df["TEN_KHOA_STD"] = df["TEN_KHOA"].where(df["TEN_KHOA"] != "", df["Khoa"])
    df["TEN_KHOA_STD"] = df["TEN_KHOA_STD"].where(df["TEN_KHOA_STD"] != "", df["MA_KHOA"])
    df["TRANG_THAI_BN"] = df["NGAY_RA"].apply(lambda x: "Ra viện" if x else "Đang điều trị")

    starts, ends, yl_dts, err_th_lt_yl, err_kq_le_th = [], [], [], [], []
    for _, r in df.iterrows():
        st_dt = _parse_bhyt_datetime(r["NGAY_TH_YL"], is_end=False)
        kq_dt = _parse_bhyt_datetime(r["NGAY_KQ"], is_end=True)
        yl_dt = _parse_bhyt_datetime(r["NGAY_YL"], is_end=False)
        if st_dt is None or kq_dt is None:
            starts.append(None)
            ends.append(None)
            yl_dts.append(None)
            err_th_lt_yl.append(False)
            err_kq_le_th.append(False)
            continue
        err_th_lt_yl.append(yl_dt is not None and st_dt < yl_dt)
        err_kq_le_th.append(kq_dt <= st_dt)
        if kq_dt < st_dt:
            kq_dt = st_dt
        starts.append(st_dt)
        ends.append(kq_dt)
        yl_dts.append(yl_dt)

    df["START_DT"] = starts
    df["END_DT"] = ends
    df["YL_DT"] = yl_dts
    df["VAO_DT"] = [_parse_bhyt_datetime(v, is_end=False) for v in df["NGAY_VAO"]]
    df["RA_DT"] = [_parse_bhyt_datetime(v, is_end=True) for v in df["NGAY_RA"]]
    df["ERR_TH_LT_YL"] = err_th_lt_yl
    df["ERR_KQ_LE_TH"] = err_kq_le_th
    # Giữ lại MA_NHOM = 15 (Giường) để bắt ĐK 1 (DV thường trùng mốc giờ với Giường cùng BS) khớp 100% checker.py
    df = df[
        (df["NGUOI_THUC_HIEN"] != "")
        & df["START_DT"].notna()
        & df["END_DT"].notna()
        & (df["TYLE_TT_NUM"] > 0)
        & (~df["MA_NHOM_STD"].isin(["10"]))
    ].copy()

    if df.empty:
        return pd.DataFrame()

    # Tách nhiều BS trên cùng 1 dòng (ngăn cách bởi ;)
    expanded_rows = []
    for _, r in df.iterrows():
        bs_list = [b.strip() for b in r["NGUOI_THUC_HIEN"].split(";") if b.strip()]
        for bs in bs_list:
            expanded_rows.append({
                "Id": r["Id"],
                "BS_CODE": bs,
                "MA_LK": r["MA_LK"],
                "MA_NHOM_STD": r["MA_NHOM_STD"],
                "TENBENHNHAN": r["TENBENHNHAN"] or f"BN {r['MA_LK']}",
                "TEN_KHOA_STD": r["TEN_KHOA_STD"] or "Chưa rõ khoa",
                "MA_DICH_VU": r["MA_DICH_VU"],
                "TEN_DICH_VU": r["TEN_DICH_VU"],
                "MA_MAY": r["MA_MAY"],
                "MA_BAC_SI": r["MA_BAC_SI"],
                "TRANG_THAI_BN": r["TRANG_THAI_BN"],
                "START_DT": r["START_DT"],
                "END_DT": r["END_DT"],
                "YL_DT": r["YL_DT"],
                "VAO_DT": r["VAO_DT"],
                "RA_DT": r["RA_DT"],
                "ERR_TH_LT_YL": bool(r["ERR_TH_LT_YL"]),
                "ERR_KQ_LE_TH": bool(r["ERR_KQ_LE_TH"]),
            })

    return pd.DataFrame(expanded_rows)


# ======================= TÍNH SƠ ĐỒ BÁC SĨ CHO 1 NGÀY =======================
def build_doctor_map_for_day(df_day, day_str="", catalogs=None, df_day_global=None):
    catalogs = catalogs or {}
    ref_dict = catalogs.get("ref_dict", {})
    dict_ten_bs = catalogs.get("dict_ten_bs", {})
    dict_dvkt_hieuluc = catalogs.get("dict_dvkt_hieuluc", {})
    dict_dvkt_trung_khoang = catalogs.get("dict_dvkt_trung_khoang", {})
    has_col_trung_khoang = catalogs.get("has_col_trung_khoang", False)
    has_ref = bool(ref_dict or dict_ten_bs or dict_dvkt_hieuluc)

    def _is_bs_expired(bs_code, check_d8):
        if not check_d8 or bs_code not in ref_dict:
            return False, ""
        den_list = ref_dict[bs_code].get("den_ngay_list", [])
        if not den_list or any(d == "" for d in den_list):
            return False, ""
        max_den = max(den_list)
        if check_d8 > max_den:
            return True, max_den
        return False, ""

    def is_check_dk4(ma_dv):
        if has_col_trung_khoang:
            if ma_dv in dict_dvkt_trung_khoang:
                return is_co_lydo(dict_dvkt_trung_khoang[ma_dv])
            return False
        if not dict_dvkt_hieuluc:
            return True
        if ma_dv in dict_dvkt_hieuluc:
            return dict_dvkt_hieuluc[ma_dv] != ""
        return True

    if df_day.empty:
        return [], pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    # Loại trừ nhóm 10 (VTYT); giữ nhóm 15 (Giường) riêng để đối chiếu ĐK 1 với DV thường cùng BS
    df_day = df_day[~df_day["MA_NHOM_STD"].isin(["10"])]
    if df_day.empty:
        return [], pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    # Dựng lịch bận & khung giờ hoạt động TOÀN VIỆN trong ngày (không bị cắt bởi bộ lọc Khoa)
    df_global = df_day_global if (df_day_global is not None and not df_day_global.empty) else df_day
    df_global = df_global[~df_global["MA_NHOM_STD"].isin(["10"])]

    pat_busy_map = {}
    mach_busy_map = {}
    mach_span_map = {}   # ma_may -> [min_start, max_end]
    doc_busy_map = {}    # bs_code -> list of (Id, MA_NHOM, START_DT, END_DT)
    doc_bed_map = {}     # bs_code -> list of (Id, START_DT, END_DT)
    doc_span_map = {}    # bs_code -> [min_start, max_end]

    day_ref_date = df_day["START_DT"].iloc[0].date()
    day_win_s = datetime.combine(day_ref_date, dt_time(0, 0, 0))
    day_win_e = datetime.combine(day_ref_date, dt_time(23, 59, 0))

    for _, rr in df_global.iterrows():
        mn_g = rr["MA_NHOM_STD"]
        bs_g = rr["BS_CODE"]
        s_g, e_g = rr["START_DT"], rr["END_DT"]
        rid_g = rr["Id"]

        if mn_g == "15":
            doc_bed_map.setdefault(bs_g, []).append({"Id": rid_g, "START_DT": s_g, "END_DT": e_g})
            continue

        doc_busy_map.setdefault(bs_g, []).append({"Id": rid_g, "MA_NHOM": mn_g, "START_DT": s_g, "END_DT": e_g})
        if bs_g not in doc_span_map:
            doc_span_map[bs_g] = [s_g, e_g]
        else:
            if s_g < doc_span_map[bs_g][0]:
                doc_span_map[bs_g][0] = s_g
            if e_g > doc_span_map[bs_g][1]:
                doc_span_map[bs_g][1] = e_g

        iv_item = (rid_g, s_g, e_g)
        pk = rr["MA_LK"] or rr["TENBENHNHAN"]
        if pk:
            pat_busy_map.setdefault(pk, []).append(iv_item)

        mm = _clean_str(rr.get("MA_MAY", "")).upper()
        if mm:
            mach_busy_map.setdefault(mm, []).append(iv_item)
            if mm not in mach_span_map:
                mach_span_map[mm] = [s_g, e_g]
            else:
                if s_g < mach_span_map[mm][0]:
                    mach_span_map[mm][0] = s_g
                if e_g > mach_span_map[mm][1]:
                    mach_span_map[mm][1] = e_g

    dept_map = {}  # ten_khoa -> list of doctor cards
    overlap_rows = []
    dk5_rows = []
    dk6_rows = []
    detail_rows = []

    for bs_code, sub in df_day.groupby("BS_CODE", sort=True):
        sub_sorted = sub.sort_values(by=["START_DT", "END_DT", "Id"], ascending=True)
        bs_name = dict_ten_bs.get(bs_code, "")
        bs_display = f"{bs_name} ({bs_code})" if bs_name else bs_code

        recs = []
        bed_recs = []
        khoa_counts = {}
        for _, r in sub_sorted.iterrows():
            tk = r["TEN_KHOA_STD"]
            rec = {
                "Id": r["Id"],
                "BS_CODE": bs_code,
                "BS_NAME": bs_name,
                "MA_LK": r["MA_LK"],
                "MA_NHOM": r["MA_NHOM_STD"],
                "TENBENHNHAN": r["TENBENHNHAN"],
                "TEN_KHOA": tk,
                "MA_DICH_VU": r["MA_DICH_VU"],
                "TEN_DICH_VU": r["TEN_DICH_VU"],
                "MA_MAY": r["MA_MAY"],
                "TRANG_THAI_BN": r["TRANG_THAI_BN"],
                "START_DT": r["START_DT"],
                "END_DT": r["END_DT"],
                "YL_DT": r.get("YL_DT", None),
                "VAO_DT": r.get("VAO_DT", None),
                "RA_DT": r.get("RA_DT", None),
                "MA_BAC_SI": str(r.get("MA_BAC_SI", "") or ""),
                "ERR_TH_LT_YL": bool(r.get("ERR_TH_LT_YL", False)),
                "ERR_KQ_LE_TH": bool(r.get("ERR_KQ_LE_TH", False)),
                "IS_DK4": is_check_dk4(r["MA_DICH_VU"]),
            }
            if rec["MA_NHOM"] == "15":
                bed_recs.append(rec)
                continue
            khoa_counts[tk] = khoa_counts.get(tk, 0) + 1
            recs.append(rec)
            detail_rows.append({
                "Ngày": day_str,
                "Khoa": tk,
                "Mã CCHN": bs_code,
                "Bác sĩ / KTV": bs_name or bs_code,
                "Mã LK": rec["MA_LK"],
                "Tên bệnh nhân": rec["TENBENHNHAN"],
                "Nhóm": rec["MA_NHOM"],
                "Tên dịch vụ": rec["TEN_DICH_VU"],
                "Mã máy": rec["MA_MAY"],
                "Bắt đầu": rec["START_DT"].strftime("%H:%M"),
                "Kết thúc": rec["END_DT"].strftime("%H:%M"),
                "Trạng thái": rec["TRANG_THAI_BN"],
            })

        if not recs:
            continue

        # Helper lấy danh sách khoảng bận TOÀN VIỆN cho 1 ca (BS toàn viện + Giường + BN toàn viện + Máy toàn viện)
        global_bs_recs = doc_busy_map.get(bs_code, recs)
        global_bs_beds = doc_bed_map.get(bs_code, bed_recs)
        bs_op_span = doc_span_map.get(bs_code, [day_win_s, day_win_e])

        def _get_busy_for_rec(target_rec):
            tid = target_rec["Id"]
            busy = []
            for x in global_bs_recs:
                if x["Id"] == tid:
                    continue
                if x.get("MA_NHOM") == "13":
                    busy.append((x["START_DT"], x["START_DT"]))
                    busy.append((x["END_DT"], x["END_DT"]))
                else:
                    busy.append((x["START_DT"], x["END_DT"]))
            for br in global_bs_beds:
                busy.append((br["START_DT"], br["START_DT"]))
                busy.append((br["END_DT"], br["END_DT"]))
            pk = target_rec["MA_LK"] or target_rec["TENBENHNHAN"]
            for oid, s, e in pat_busy_map.get(pk, []):
                if oid != tid:
                    busy.append((s, e))
            mm = _clean_str(target_rec.get("MA_MAY", "")).upper()
            if mm:
                for oid, s, e in mach_busy_map.get(mm, []):
                    if oid != tid:
                        busy.append((s, e))
            return busy

        def _suggest_for_rec(target_rec):
            op_s, op_e = bs_op_span[0], bs_op_span[1]
            mm = _clean_str(target_rec.get("MA_MAY", "")).upper()
            if mm and mm in mach_span_map:
                m_s, m_e = mach_span_map[mm]
                if m_s > op_s:
                    op_s = m_s
                if m_e < op_e:
                    op_e = m_e
            if target_rec.get("MA_NHOM") == "13":
                return _suggest_exam_point_slots(
                    target_rec, global_bs_recs, global_bs_beds, day_win_s, day_win_e,
                    op_start=bs_op_span[0], op_end=bs_op_span[1],
                )
            return _suggest_free_slots(
                target_rec, _get_busy_for_rec(target_rec), day_win_s, day_win_e,
                op_start=op_s, op_end=op_e,
            )

        # Khoa chính của BS trong ngày (khoa có nhiều lượt thực hiện nhất)
        main_khoa = max(khoa_counts.items(), key=lambda x: x[1])[0] if khoa_counts else "Chưa rõ khoa"

        doc_overlaps = []
        doc_dk5 = []
        doc_dk6 = []
        seen_pairs = set()
        n_dk1 = n_dk2 = n_dk4 = 0

        # ----- ĐK 5 (BS lạ, hết hiệu lực DEN_NGAY, Sai CK, DVKT ngoài Cổng) & ĐK 6 (Logic TG) -----
        for rec in recs:
            d8_th = _norm_d8(rec["START_DT"])
            yl_dt = rec.get("YL_DT")
            if pd.isna(yl_dt):
                yl_dt = None
            d8_yl = _norm_d8(yl_dt)
            ma_dv = rec["MA_DICH_VU"]
            ten_dv = rec["TEN_DICH_VU"]
            t_span = f"{rec['START_DT'].strftime('%H:%M')} → {rec['END_DT'].strftime('%H:%M')}"

            # ĐK 6: Sai logic thời gian
            if rec.get("ERR_TH_LT_YL"):
                row6 = {
                    "Ngày": day_str,
                    "Loại lỗi": "ĐK 6: TH < YL",
                    "Khoa": rec["TEN_KHOA"],
                    "Bác sĩ / KTV": bs_display,
                    "Tên bệnh nhân": rec["TENBENHNHAN"],
                    "Tên dịch vụ": ten_dv,
                    "Giờ YL": yl_dt.strftime("%H:%M") if yl_dt else "",
                    "Giờ TH → KQ": t_span,
                    "💡 Gợi ý giờ sửa": _suggest_for_rec(rec),
                }
                dk6_rows.append(row6)
                doc_dk6.append(row6)
            if rec.get("ERR_KQ_LE_TH"):
                row6 = {
                    "Ngày": day_str,
                    "Loại lỗi": "ĐK 6: KQ <= TH",
                    "Khoa": rec["TEN_KHOA"],
                    "Bác sĩ / KTV": bs_display,
                    "Tên bệnh nhân": rec["TENBENHNHAN"],
                    "Tên dịch vụ": ten_dv,
                    "Giờ YL": yl_dt.strftime("%H:%M") if yl_dt else "",
                    "Giờ TH → KQ": t_span,
                    "💡 Gợi ý giờ sửa": _suggest_for_rec(rec),
                }
                dk6_rows.append(row6)
                doc_dk6.append(row6)

            # ĐK 5: Cấu hình BS / Chuyên khoa / DVKT
            if has_ref:
                # BS ra y lệnh hết hiệu lực
                for bs_yl in [b.strip() for b in rec.get("MA_BAC_SI", "").split(";") if b.strip()]:
                    exp_yl, max_d_yl = _is_bs_expired(bs_yl, d8_yl)
                    if exp_yl:
                        r5 = {
                            "Ngày": day_str,
                            "Loại lỗi": f"ĐK 5: BS ra YL hết hiệu lực ({bs_yl} - đến {_fmt_d8(max_d_yl)})",
                            "Khoa": rec["TEN_KHOA"],
                            "Bác sĩ / KTV": bs_display,
                            "Tên bệnh nhân": rec["TENBENHNHAN"],
                            "Tên dịch vụ": ten_dv,
                            "Giờ TH → KQ": t_span,
                        }
                        dk5_rows.append(r5)
                        doc_dk5.append(r5)

                # BS thực hiện lạ / hết hiệu lực / Sai chuyên khoa
                if dict_ten_bs and bs_code not in dict_ten_bs:
                    r5 = {
                        "Ngày": day_str,
                        "Loại lỗi": f"ĐK 5: BS lạ ngoài danh mục ({bs_code})",
                        "Khoa": rec["TEN_KHOA"],
                        "Bác sĩ / KTV": bs_display,
                        "Tên bệnh nhân": rec["TENBENHNHAN"],
                        "Tên dịch vụ": ten_dv,
                        "Giờ TH → KQ": t_span,
                    }
                    dk5_rows.append(r5)
                    doc_dk5.append(r5)
                elif bs_code in ref_dict:
                    exp_th, max_d_th = _is_bs_expired(bs_code, d8_th or d8_yl)
                    if exp_th:
                        r5 = {
                            "Ngày": day_str,
                            "Loại lỗi": f"ĐK 5: BS hết hiệu lực ({bs_code} - đến {_fmt_d8(max_d_th)})",
                            "Khoa": rec["TEN_KHOA"],
                            "Bác sĩ / KTV": bs_display,
                            "Tên bệnh nhân": rec["TENBENHNHAN"],
                            "Tên dịch vụ": ten_dv,
                            "Giờ TH → KQ": t_span,
                        }
                        dk5_rows.append(r5)
                        doc_dk5.append(r5)
                    elif rec["MA_NHOM"] == "13":
                        bs_info = ref_dict[bs_code]
                        if not bs_info.get("allow_all_exams", False):
                            ma_ck_list = bs_info.get("ma_ck_list", [])
                            ten_ck_set = bs_info.get("ten_ck_lower_set", set())
                            ok_ma = (ma_dv in ma_ck_list) or any(ma_dv.startswith(ck + ".") for ck in ma_ck_list)
                            ok_ten = (ten_dv.lower() in ten_ck_set) if ten_dv else False
                            if not (ok_ma or ok_ten):
                                r5 = {
                                    "Ngày": day_str,
                                    "Loại lỗi": f"ĐK 5: Sai chuyên khoa ({bs_info['display_str']})",
                                    "Khoa": rec["TEN_KHOA"],
                                    "Bác sĩ / KTV": bs_display,
                                    "Tên bệnh nhân": rec["TENBENHNHAN"],
                                    "Tên dịch vụ": ten_dv,
                                    "Giờ TH → KQ": t_span,
                                }
                                dk5_rows.append(r5)
                                doc_dk5.append(r5)

                # DVKT chưa có trên Cổng
                if dict_dvkt_hieuluc and ma_dv and ma_dv not in dict_dvkt_hieuluc:
                    r5 = {
                        "Ngày": day_str,
                        "Loại lỗi": f"ĐK 5: DVKT chưa có trên Cổng ({ma_dv})",
                        "Khoa": rec["TEN_KHOA"],
                        "Bác sĩ / KTV": bs_display,
                        "Tên bệnh nhân": rec["TENBENHNHAN"],
                        "Tên dịch vụ": ten_dv,
                        "Giờ TH → KQ": t_span,
                    }
                    dk5_rows.append(r5)
                    doc_dk5.append(r5)

        for i in range(len(recs)):
            r1 = recs[i]
            s1, e1 = r1["START_DT"], r1["END_DT"]
            m1 = r1["MA_NHOM"]
            for j in range(i + 1, len(recs)):
                r2 = recs[j]
                s2, e2 = r2["START_DT"], r2["END_DT"]
                if s2 > e1:
                    break  # Đã sắp theo START_DT tăng dần
                if r1["Id"] == r2["Id"]:
                    continue
                m2 = r2["MA_NHOM"]

                # Kiểm tra ĐK 1: Trùng mốc giờ (bỏ qua nhóm 1, trống)
                hit_dk1 = False
                if m1 not in ("1", "") and m2 not in ("1", ""):
                    if (s2 == s1) or (e2 == s1) or (s2 == e1) or (e2 == e1):
                        hit_dk1 = True

                # Kiểm tra ĐK 2: Công khám (13) trong khoảng giờ CLS/TT (không thuộc 1, 10, 13, trống)
                hit_dk2 = False
                if m1 == "13" and m2 not in ("1", "10", "13", ""):
                    if (s2 <= s1 <= e2) or (s2 <= e1 <= e2):
                        hit_dk2 = True
                elif m2 == "13" and m1 not in ("1", "10", "13", ""):
                    if (s1 <= s2 <= e1) or (s1 <= e2 <= e1):
                        hit_dk2 = True

                # Kiểm tra ĐK 4: Trùng khoảng giờ CLS/TT (cả 2 đều check trùng khoảng = Có)
                hit_dk4 = False
                if (
                    r1["IS_DK4"] and r2["IS_DK4"]
                    and m1 not in ("1", "10", "13", "")
                    and m2 not in ("1", "10", "13", "")
                ):
                    if s2 <= e1 and e2 >= s1:
                        hit_dk4 = True

                if not (hit_dk1 or hit_dk2 or hit_dk4):
                    continue

                tags = []
                if hit_dk1:
                    tags.append("ĐK 1")
                    n_dk1 += 1
                if hit_dk2:
                    tags.append("ĐK 2")
                    n_dk2 += 1
                if hit_dk4:
                    tags.append("ĐK 4")
                    n_dk4 += 1

                pair_key = (bs_code, tuple(sorted([r1["Id"], r2["Id"]])), tuple(tags))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)

                ov_s = max(s1, s2)
                ov_e = min(e1, e2)
                mins = max(0, int((ov_e - ov_s).total_seconds() // 60))
                pair_idx = len(doc_overlaps) + 1
                suggest_txt = _suggest_for_rec(r2)
                ov_row = {
                    "Ngày": day_str,
                    "Cặp": f"#{pair_idx}",
                    "Loại lỗi": " + ".join(tags),
                    "Khoa": main_khoa,
                    "Bác sĩ / KTV": bs_display,
                    "BN 1": r1["TENBENHNHAN"],
                    "DV 1": r1["TEN_DICH_VU"],
                    "Giờ 1": f"{s1.strftime('%H:%M')} → {e1.strftime('%H:%M')}",
                    "BN 2": r2["TENBENHNHAN"],
                    "DV 2": r2["TEN_DICH_VU"],
                    "Giờ 2": f"{s2.strftime('%H:%M')} → {e2.strftime('%H:%M')}",
                    "Phút trùng": mins,
                    "💡 Gợi ý giờ sửa (DV 2)": suggest_txt,
                    "_id1": r1["Id"],
                    "_id2": r2["Id"],
                }
                overlap_rows.append({k: v for k, v in ov_row.items() if not k.startswith("_")})
                doc_overlaps.append(ov_row)

        # ----- ĐK 1 (DV thường trùng mốc giờ với chỉ định / kết thúc Giường MA_NHOM=15 cùng BS) -----
        conflicting_beds = {}
        for r1 in recs:
            m1 = r1["MA_NHOM"]
            if m1 in ("1", ""):
                continue
            s1, e1 = r1["START_DT"], r1["END_DT"]
            for rb in bed_recs:
                if r1["Id"] == rb["Id"]:
                    continue
                sb, eb = rb["START_DT"], rb["END_DT"]
                if (sb == s1) or (eb == s1) or (sb == e1) or (eb == e1):
                    pair_key = (bs_code, tuple(sorted([r1["Id"], rb["Id"]])), ("ĐK 1 (Giường)",))
                    if pair_key in seen_pairs:
                        continue
                    seen_pairs.add(pair_key)
                    n_dk1 += 1
                    pair_idx = len(doc_overlaps) + 1
                    conflicting_beds[rb["Id"]] = rb
                    suggest_txt = _suggest_for_rec(r1)
                    ov_row = {
                        "Ngày": day_str,
                        "Cặp": f"#{pair_idx}",
                        "Loại lỗi": "ĐK 1 (Trùng mốc Giường)",
                        "Khoa": main_khoa,
                        "Bác sĩ / KTV": bs_display,
                        "BN 1": r1["TENBENHNHAN"],
                        "DV 1": r1["TEN_DICH_VU"],
                        "Giờ 1": f"{s1.strftime('%H:%M')} → {e1.strftime('%H:%M')}",
                        "BN 2": rb["TENBENHNHAN"],
                        "DV 2": f"🛏️ {rb['TEN_DICH_VU']}",
                        "Giờ 2": f"{sb.strftime('%d/%m %H:%M')} → {eb.strftime('%d/%m %H:%M')}",
                        "Phút trùng": 0,
                        "💡 Gợi ý giờ sửa (DV 2)": f"Đổi DV 1: {suggest_txt}",
                        "_id1": r1["Id"],
                        "_id2": rb["Id"],
                    }
                    overlap_rows.append({k: v for k, v in ov_row.items() if not k.startswith("_")})
                    doc_overlaps.append(ov_row)

        display_recs = recs + list(conflicting_beds.values())
        display_recs.sort(key=lambda x: (x["START_DT"], x["END_DT"], x["Id"]))

        unique_patients = len({r["MA_LK"] or r["TENBENHNHAN"] for r in recs})
        min_start = min(r["START_DT"] for r in recs)
        max_end = max(r["END_DT"] for r in recs)

        card = {
            "bs_code": bs_code,
            "bs_name": bs_name or bs_code,
            "bs_display": bs_display,
            "main_khoa": main_khoa,
            "n_cases": len(recs),
            "n_patients": unique_patients,
            "min_start": min_start,
            "max_end": max_end,
            "n_overlaps": len(doc_overlaps),
            "n_dk1": n_dk1,
            "n_dk2": n_dk2,
            "n_dk4": n_dk4,
            "n_dk5": len(doc_dk5),
            "n_dk6": len(doc_dk6),
            "total_err": len(doc_overlaps) + len(doc_dk5) + len(doc_dk6),
            "status": "overlap" if (doc_overlaps or doc_dk5 or doc_dk6) else "ok",
            "records": display_recs,
            "overlaps": doc_overlaps,
            "dk5_list": doc_dk5,
            "dk6_list": doc_dk6,
        }
        dept_map.setdefault(main_khoa, []).append(card)

    depts = []
    for tk in sorted(dept_map.keys()):
        cards = sorted(dept_map[tk], key=lambda x: (-x["total_err"], x["bs_name"]))
        depts.append({
            "ten_khoa": tk,
            "total_docs": len(cards),
            "total_cases": sum(c["n_cases"] for c in cards),
            "overlap_docs": sum(1 for c in cards if c["n_overlaps"] > 0),
            "total_overlaps": sum(c["n_overlaps"] for c in cards),
            "doctors": cards,
        })

    df_ov = pd.DataFrame(overlap_rows)
    if not df_ov.empty:
        df_ov = df_ov.sort_values(by=["Khoa", "Bác sĩ / KTV", "Giờ 1"]).reset_index(drop=True)

    return depts, pd.DataFrame(detail_rows), df_ov, pd.DataFrame(dk5_rows), pd.DataFrame(dk6_rows)


@st.cache_data(show_spinner=False)
def _compute_doctor_daily_packs_cached(
    doc_mtime,
    ref_path,
    ref_mtime,
    tu_ngay_iso,
    den_ngay_iso,
    sel_khoa_tuple,
):
    saved = load_doctor_dataset()
    catalogs = _get_doc_catalogs(ref_path)
    df_all = saved["df_doc"] if saved else pd.DataFrame()

    tu_ngay = date.fromisoformat(tu_ngay_iso)
    den_ngay = date.fromisoformat(den_ngay_iso)
    range_start = datetime.combine(tu_ngay, dt_time(0, 0, 0))
    range_end = datetime.combine(den_ngay, dt_time(23, 59, 59))
    total_days = (den_ngay - tu_ngay).days + 1

    if not df_all.empty:
        mask = (df_all["START_DT"] <= range_end) & (df_all["END_DT"] >= range_start)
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

        depts, day_detail, day_ov, day_dk5, day_dk6 = build_doctor_map_for_day(
            df_day, day_str=date_str, catalogs=catalogs, df_day_global=df_day_global
        )
        n_ov = len(day_ov)
        daily_packs.append({
            "cur_d": cur_d,
            "date_str": date_str,
            "depts": depts,
            "detail": day_detail,
            "ov": day_ov,
            "dk5": day_dk5,
            "dk6": day_dk6,
            "n_docs": sum(d["total_docs"] for d in depts),
            "n_cases": sum(d["total_cases"] for d in depts),
            "n_ov_docs": sum(d["overlap_docs"] for d in depts),
            "n_ov": n_ov,
        })

        if not day_ov.empty:
            all_ov_frames.append(day_ov)
        if not day_dk5.empty:
            all_dk5_frames.append(day_dk5)
        if not day_dk6.empty:
            all_dk6_frames.append(day_dk6)
        if not day_detail.empty:
            all_detail_frames.append(day_detail)
        for d in depts:
            all_summary_rows.append({
                "Ngày": date_str,
                "Khoa": d["ten_khoa"],
                "Số BS/KTV": d["total_docs"],
                "Tổng số ca": d["total_cases"],
                "BS có trùng giờ": d["overlap_docs"],
                "Tổng cặp trùng": d["total_overlaps"],
            })

    df_all_ov = pd.concat(all_ov_frames, ignore_index=True) if all_ov_frames else pd.DataFrame()
    df_all_dk5 = pd.concat(all_dk5_frames, ignore_index=True) if all_dk5_frames else pd.DataFrame()
    df_all_dk6 = pd.concat(all_dk6_frames, ignore_index=True) if all_dk6_frames else pd.DataFrame()
    df_all_detail = pd.concat(all_detail_frames, ignore_index=True) if all_detail_frames else pd.DataFrame()
    df_all_summary = pd.DataFrame(all_summary_rows)
    return daily_packs, df_all_ov, df_all_dk5, df_all_dk6, df_all_detail, df_all_summary


def _build_doctor_excel_bytes(df_summary, df_ov, df_detail, df_dk5=None, df_dk6=None):
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df_summary.to_excel(writer, sheet_name="TongHop_TheoNgay", index=False)
        df_ov.to_excel(writer, sheet_name="Trung_Gio_DK124", index=False)
        if df_dk5 is not None and not df_dk5.empty:
            df_dk5.to_excel(writer, sheet_name="CauHinh_CK_DVKT_DK5", index=False)
        if df_dk6 is not None and not df_dk6.empty:
            df_dk6.to_excel(writer, sheet_name="Logic_ThoiGian_DK6", index=False)
        df_detail.to_excel(writer, sheet_name="ChiTiet_BacSi", index=False)
    buf.seek(0)
    return buf.getvalue()


# ======================= POPUP XEM CHI TIẾT 1 BÁC SĨ =======================
@st.dialog("Chi tiết lịch làm việc & Trùng giờ Bác sĩ", width="large")
def _show_doctor_modal(card, day_str=""):
    st.markdown(
        f"""<div style="margin-top:-10px;margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid #E2E8F0;">
            <div style="font-size:17px;font-weight:700;color:#0F172A;">👨‍⚕️ {html.escape(card['bs_display'])}</div>
            <div style="font-size:12.5px;color:#64748B;margin-top:2px;">{html.escape(card['main_khoa'])} • Ngày {html.escape(day_str)} • {card['n_cases']} lượt • {card['n_patients']} BN • {card['min_start'].strftime('%H:%M')} → {card['max_end'].strftime('%H:%M')}</div>
        </div>""",
        unsafe_allow_html=True,
    )

    if card.get("dk5_list"):
        st.error(f"🚨 **ĐK 5 — Lỗi Cấu hình / Sai chuyên khoa / DVKT ({len(card['dk5_list'])}):**")
        st.dataframe(pd.DataFrame(card["dk5_list"]).drop(columns=["Ngày", "Bác sĩ / KTV"], errors="ignore"), use_container_width=True, hide_index=True)
    if card.get("dk6_list"):
        st.error(f"🚨 **ĐK 6 — Sai logic thời gian ({len(card['dk6_list'])}):**")
        st.dataframe(pd.DataFrame(card["dk6_list"]).drop(columns=["Ngày", "Bác sĩ / KTV"], errors="ignore"), use_container_width=True, hide_index=True)
    id_to_pair_num = {}
    if card["overlaps"]:
        st.error(f"🚨 **ĐK 1, 2, 4 — Trùng giờ Bác sĩ ({len(card['overlaps'])} cặp):**")
        for p_i, ov in enumerate(card["overlaps"], start=1):
            for k_id in ("_id1", "_id2"):
                rid = ov.get(k_id)
                if rid and rid not in id_to_pair_num:
                    id_to_pair_num[rid] = p_i

        df_ov_modal = pd.DataFrame(card["overlaps"]).drop(
            columns=["Ngày", "Khoa", "Bác sĩ / KTV", "_id1", "_id2"], errors="ignore"
        )

        def _style_ov_modal(row):
            styles = [""] * len(row)
            for idx_c, col_n in enumerate(row.index):
                if col_n in ("Giờ 1", "Giờ 2"):
                    styles[idx_c] = "background-color: #FEE2E2; color: #B91C1C; font-weight: 700;"
                elif col_n.startswith("💡"):
                    styles[idx_c] = "background-color: #DCFCE7; color: #166534; font-weight: 700;"
            return styles

        st.dataframe(
            df_ov_modal.style.apply(_style_ov_modal, axis=1),
            use_container_width=True,
            hide_index=True,
        )
    if not (card["overlaps"] or card.get("dk5_list") or card.get("dk6_list")):
        st.success(f"✅ Bác sĩ / KTV sạch lỗi (ĐK 1, 2, 4, 5, 6) trong ngày {day_str}.")

    st.markdown("**📋 Toàn bộ ca thực hiện trong ngày (đổ màu trùng theo cặp):**")
    rows = []
    row_pair_nums = []
    for idx, r in enumerate(card["records"], start=1):
        p_num = id_to_pair_num.get(r["Id"], 0)
        row_pair_nums.append(p_num)
        rows.append({
            "STT": idx,
            "Cặp lỗi": f"Cặp #{p_num}" if p_num else "",
            "Bắt đầu": r["START_DT"].strftime("%H:%M") if r["MA_NHOM"] != "15" else r["START_DT"].strftime("%d/%m %H:%M"),
            "Kết thúc": r["END_DT"].strftime("%H:%M") if r["MA_NHOM"] != "15" else r["END_DT"].strftime("%d/%m %H:%M"),
            "Tên bệnh nhân": r["TENBENHNHAN"],
            "Nhóm": r["MA_NHOM"],
            "Tên dịch vụ": ("🛏️ " + r["TEN_DICH_VU"]) if r["MA_NHOM"] == "15" else r["TEN_DICH_VU"],
            "Khoa": r["TEN_KHOA"],
            "Mã máy": r["MA_MAY"],
            "Trạng thái": r["TRANG_THAI_BN"],
        })
    df_all_day_modal = pd.DataFrame(rows)

    def _style_pair_rows(df_in):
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
        df_all_day_modal.style.apply(_style_pair_rows, axis=None),
        use_container_width=True,
        hide_index=True,
        height=340,
    )

    c_sp, c_close = st.columns([5, 1])
    with c_close:
        if st.button("Đóng", use_container_width=True, key=f"close_doc_{day_str}_{card['bs_code']}"):
            st.rerun()


# ======================= CSS & RENDER LƯỚI THẺ BÁC SĨ =======================
def _inject_doctor_css():
    st.markdown(
        """
        <style>
        .doc-dept-bar {
            background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px;
            padding: 9px 14px; margin: 10px 0 8px 0;
            display: flex; justify-content: space-between; align-items: center;
            flex-wrap: wrap; gap: 8px;
            box-shadow: 0 1px 2px rgba(15,23,42,.04);
        }
        .doc-dept-title { font-size: 14px; font-weight: 700; color: #0F172A; }
        .doc-dept-meta { font-size: 12px; color: #475569; display: flex; gap: 10px; flex-wrap: wrap; }
        .doc-card {
            border-radius: 8px; padding: 8px 10px; border: 1px solid;
            border-bottom-left-radius: 0; border-bottom-right-radius: 0; border-bottom: none;
            font-size: 12px; line-height: 1.38; min-height: 92px;
        }
        .doc-ok      { background: #EFF6FF; border-color: #93C5FD; color: #1E40AF; }
        .doc-overlap { background: #FEF2F2; border: 2px solid #DC2626; color: #991B1B; }
        .doc-top { display: flex; justify-content: space-between; align-items: center; font-weight: 700; margin-bottom: 3px; gap: 4px; }
        .doc-name { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .doc-badge { font-size: 10px; padding: 1px 6px; border-radius: 999px; font-weight: 700; white-space: nowrap; }
        .dbadge-ok      { background: #DBEAFE; color: #1D4ED8; }
        .dbadge-overlap { background: #DC2626; color: #FFFFFF; }
        .doc-sub { font-size: 10.5px; color: #64748B; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .doc-stat { font-size: 11.5px; font-weight: 600; color: #0F172A; margin-top: 3px; }
        .doc-warn { font-size: 10.5px; font-weight: 700; color: #B91C1C; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_doctor_dept(dept, status_filter, search_kw, key_prefix="doc", day_str=""):
    kw = search_kw.strip().lower()
    visible = []
    for c in dept["doctors"]:
        if status_filter == "🚨 Chỉ BS có trùng giờ" and c["n_overlaps"] == 0:
            continue
        if status_filter == "✅ BS sạch (không trùng)" and c["n_overlaps"] > 0:
            continue
        if kw:
            hay = (
                f"{c['bs_code']} {c['bs_name']} {c['main_khoa']} "
                + " ".join(f"{r['TENBENHNHAN']} {r['TEN_DICH_VU']}" for r in c["records"])
            ).lower()
            if kw not in hay:
                continue
        visible.append(c)

    if not visible:
        return

    ov_badge_html = (
        f'<span style="color:#DC2626;background:#FEF2F2;padding:1px 6px;border-radius:5px;border:1px solid #FCA5A5;">'
        f'🚨 BS trùng: <b>{dept["overlap_docs"]}</b> ({dept["total_overlaps"]} cặp)</span>'
        if dept["overlap_docs"] > 0 else '<span style="color:#15803D;">✅ Không trùng</span>'
    )
    st.markdown(
        f"""<div class="doc-dept-bar">
            <div class="doc-dept-title">🏥 {html.escape(dept['ten_khoa'])}</div>
            <div class="doc-dept-meta">
                <span>Số BS/KTV: <b>{dept['total_docs']}</b></span>
                <span>Tổng ca: <b>{dept['total_cases']:,}</b></span>{ov_badge_html}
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
                    cls, bcls = "doc-overlap", "dbadge-overlap"
                    lbl = f"LỖI ({c['total_err']})"
                    w_parts = []
                    if c["n_dk1"] > 0:
                        w_parts.append(f"ĐK1:{c['n_dk1']}")
                    if c["n_dk2"] > 0:
                        w_parts.append(f"ĐK2:{c['n_dk2']}")
                    if c["n_dk4"] > 0:
                        w_parts.append(f"ĐK4:{c['n_dk4']}")
                    if c.get("n_dk5", 0) > 0:
                        w_parts.append(f"ĐK5:{c['n_dk5']}")
                    if c.get("n_dk6", 0) > 0:
                        w_parts.append(f"ĐK6:{c['n_dk6']}")
                    warn_html = f"<div class='doc-warn'>🚨 {' • '.join(w_parts)}</div>"
                else:
                    cls, bcls = "doc-ok", "dbadge-ok"
                    lbl = f"{c['n_cases']} ca"
                    warn_html = "<div class='doc-sub' style='color:#15803D;font-weight:600;margin-top:3px;'>✅ Không trùng giờ</div>"

                time_span = f"{c['min_start'].strftime('%H:%M')} → {c['max_end'].strftime('%H:%M')}"
                st.markdown(
                    f"<div class='doc-card {cls}'>"
                    f"  <div class='doc-top'><span class='doc-name' title='{html.escape(c['bs_name'])}'>{html.escape(c['bs_name'])}</span>"
                    f"  <span class='doc-badge {bcls}'>{lbl}</span></div>"
                    f"  <div class='doc-sub' title='{html.escape(c['bs_code'])}'>{html.escape(c['bs_code'])}</div>"
                    f"  <div class='doc-stat'>{c['n_cases']} ca • {c['n_patients']} BN • {time_span}</div>"
                    f"  {warn_html}"
                    f"</div>",
                    unsafe_allow_html=True,
                )
                if st.button(
                    f"👁️ Xem ({c['n_cases']} ca)",
                    key=f"btn_{key_prefix}_{dept['ten_khoa']}_{c['bs_code']}",
                    use_container_width=True,
                ):
                    _show_doctor_modal(c, day_str=day_str)


# ======================= TRANG CHÍNH: SƠ ĐỒ BÁC SĨ =======================
def page_doctor_management(ref_path=None, render_kpi_fn=None):
    _inject_doctor_css()
    st.markdown(
        "<div class='section-title'>👨‍⚕️ Sơ đồ & Kiểm tra trùng giờ Bác sĩ / KTV theo từng ngày (ĐK 1 • ĐK 2 • ĐK 4)</div>",
        unsafe_allow_html=True,
    )

    saved = load_doctor_dataset()
    df_all = saved["df_doc"] if saved else pd.DataFrame()

    if df_all.empty:
        st.info(
            "ℹ️ Chưa có dữ liệu Bác sĩ (`NGUOI_THUC_HIEN`). Hãy bấm **🚀 Quét lỗi & Nạp Giường** ở Sidebar để hệ thống tự trích xuất."
        )
        return

    min_d = df_all["START_DT"].min().date()
    max_d = df_all["END_DT"].max().date()
    khoa_opts = sorted([k for k in df_all["TEN_KHOA_STD"].dropna().unique().tolist() if k])

    if "doc_applied_filter" not in st.session_state:
        default_tu = max(min_d, max_d - timedelta(days=6)) if max_d >= min_d else min_d
        st.session_state["doc_applied_filter"] = {
            "tu_ngay": default_tu,
            "den_ngay": max_d,
            "sel_khoa": [],
            "status_filter": "🚨 Chỉ BS có trùng giờ",
            "search_kw": "",
        }
    flt = st.session_state["doc_applied_filter"]

    with st.form("doc_search_form", clear_on_submit=False):
        c1, c2, c3, c4, c5 = st.columns([1.0, 1.0, 1.8, 1.4, 0.85], gap="small", vertical_alignment="bottom")
        with c1:
            in_tu = st.date_input("Từ ngày", value=flt["tu_ngay"], format="DD/MM/YYYY")
        with c2:
            in_den = st.date_input("Đến ngày", value=flt["den_ngay"], format="DD/MM/YYYY")
        with c3:
            in_khoa = st.multiselect("Khoa", options=khoa_opts, default=[x for x in flt["sel_khoa"] if x in khoa_opts], placeholder="Tất cả khoa...")
        with c4:
            st_opts = ["Tất cả", "🚨 Chỉ BS có trùng giờ", "✅ BS sạch (không trùng)"]
            in_st = st.selectbox("Trạng thái BS", options=st_opts, index=st_opts.index(flt["status_filter"]) if flt["status_filter"] in st_opts else 0)
        with c5:
            submitted = st.form_submit_button("🔍 Lọc", type="primary", use_container_width=True)

        in_kw = st.text_input("Tìm nhanh", value=flt["search_kw"], placeholder="🔎 Tìm Tên BS, Mã CCHN, Tên BN, Dịch vụ...", label_visibility="collapsed")

        if submitted:
            st.session_state["doc_applied_filter"] = {
                "tu_ngay": in_tu,
                "den_ngay": in_den,
                "sel_khoa": in_khoa,
                "status_filter": in_st,
                "search_kw": in_kw,
            }
            flt = st.session_state["doc_applied_filter"]

    tu_ngay, den_ngay = flt["tu_ngay"], flt["den_ngay"]
    if tu_ngay > den_ngay:
        st.error("⚠️ 'Từ ngày' phải nhỏ hơn hoặc bằng 'Đến ngày'.")
        return

    total_days = (den_ngay - tu_ngay).days + 1
    if total_days > 62:
        st.warning(f"⚠️ Khoảng thời gian dài **{total_days} ngày** (tối đa 62 ngày/lần). Vui lòng thu hẹp lại.")
        return

    doc_mtime = os.path.getmtime(DOC_LATEST_FILE) if os.path.exists(DOC_LATEST_FILE) else 0.0
    ref_mtime = os.path.getmtime(ref_path) if (ref_path and os.path.exists(ref_path)) else 0.0
    daily_packs, df_all_ov, df_all_dk5, df_all_dk6, df_all_detail, df_all_summary = _compute_doctor_daily_packs_cached(
        doc_mtime,
        ref_path,
        ref_mtime,
        tu_ngay.isoformat(),
        den_ngay.isoformat(),
        tuple(sorted(flt["sel_khoa"])),
    )

    days_with_ov = sum(1 for p in daily_packs if p["n_ov"] > 0)
    total_ov = len(df_all_ov)
    total_cases = sum(p["n_cases"] for p in daily_packs)
    max_ov_docs = max((p["n_ov_docs"] for p in daily_packs), default=0)

    total_dk5 = len(df_all_dk5)
    total_dk6 = len(df_all_dk6)
    kpi_items = [
        ("Số ngày xem", f"{total_days:,}", "#1565C0"),
        ("Tổng lượt thực hiện", f"{total_cases:,}", "#0288D1"),
        ("ĐK 1,2,4: Trùng BS", f"{total_ov:,}", "#C62828" if total_ov else "#15803D"),
        ("ĐK 5: Cấu hình / CK", f"{total_dk5:,}", "#7B1FA2" if total_dk5 else "#64748B"),
        ("ĐK 6: Logic T.Gian", f"{total_dk6:,}", "#00796B" if total_dk6 else "#64748B"),
    ]
    if render_kpi_fn:
        render_kpi_fn(kpi_items)
    else:
        cols = st.columns(len(kpi_items))
        for col, (lbl, val, _) in zip(cols, kpi_items):
            col.metric(lbl, val)

    tab_daily, tab_ov, tab_tbl = st.tabs([
        "📅 Sơ đồ Bác sĩ theo từng ngày (Mở chi tiết)",
        f"⚠️ Tổng hợp trùng giờ Bác sĩ ({total_ov})",
        "📋 Danh sách chi tiết theo ngày",
    ])

    with tab_daily:
        c_chk, c_hint = st.columns([1.4, 2.6], vertical_alignment="center")
        with c_chk:
            only_conflict_days = st.checkbox("Chỉ hiện những ngày có trùng giờ Bác sĩ", value=True, key="doc_only_conflict_days")
        with c_hint:
            st.caption("⚡ Chế độ chống lag: chọn 1 ngày bên dưới để vẽ lưới thẻ Bác sĩ (chuẩn ĐK 1, ĐK 2, ĐK 4).")

        filtered_packs = [p for p in daily_packs if not (only_conflict_days and p["n_ov"] == 0)]
        if not filtered_packs:
            st.success("✅ Không có ngày nào bị trùng giờ Bác sĩ trong khoảng thời gian đã chọn.")
        else:
            day_options = []
            pack_by_lbl = {}
            ov_rows = []
            for p in filtered_packs:
                st_txt = f"🚨 {p['n_ov']} cặp trùng ({p['n_ov_docs']} BS)" if p["n_ov"] > 0 else "✅ Không trùng"
                opt_lbl = f"{p['date_str']}  |  {st_txt}  |  {p['n_docs']} BS • {p['n_cases']:,} ca"
                day_options.append(opt_lbl)
                pack_by_lbl[opt_lbl] = p
                ov_rows.append({
                    "Ngày": p["date_str"],
                    "Trạng thái": st_txt,
                    "Số BS/KTV": p["n_docs"],
                    "Tổng số ca": p["n_cases"],
                    "BS bị trùng": p["n_ov_docs"],
                    "Tổng cặp trùng": p["n_ov"],
                })

            if len(filtered_packs) > 1:
                with st.expander(f"📊 Bảng tổng quan nhanh {len(filtered_packs)} ngày (nhấn để mở/thu gọn)", expanded=False):
                    st.dataframe(pd.DataFrame(ov_rows), use_container_width=True, hide_index=True)

            default_idx = len(day_options) - 1
            prev_d = st.session_state.get("doc_selected_day")
            if prev_d:
                for i_o, lbl in enumerate(day_options):
                    if lbl.startswith(prev_d):
                        default_idx = i_o
                        break

            chosen_lbl = st.selectbox("📅 Chọn ngày cần xem sơ đồ Bác sĩ:", options=day_options, index=default_idx, key="doc_day_selector")
            pack = pack_by_lbl[chosen_lbl]
            st.session_state["doc_selected_day"] = pack["date_str"]

            if not pack["dk5"].empty:
                st.error(f"🚨 **ĐK 5 — Lỗi Cấu hình (BS lạ / Hết hạn / Sai CK / DVKT ngoài Cổng) ngày {pack['date_str']} ({len(pack['dk5'])}):**")
                st.dataframe(pack["dk5"], use_container_width=True, hide_index=True)
            if not pack["dk6"].empty:
                st.error(f"🚨 **ĐK 6 — Sai logic thời gian (TH < YL / KQ <= TH) ngày {pack['date_str']} ({len(pack['dk6'])}):**")
                st.dataframe(pack["dk6"], use_container_width=True, hide_index=True)
            if not pack["ov"].empty:
                st.error(f"🚨 **ĐK 1, 2, 4 — Danh sách trùng giờ Bác sĩ ngày {pack['date_str']} ({len(pack['ov'])} cặp):**")
                st.dataframe(pack["ov"], use_container_width=True, hide_index=True)

            for d in pack["depts"]:
                _render_doctor_dept(
                    d,
                    flt["status_filter"],
                    flt["search_kw"],
                    key_prefix=f"doc_{pack['cur_d'].strftime('%Y%m%d')}",
                    day_str=pack["date_str"],
                )

            if not pack["detail"].empty:
                day_sum = pd.DataFrame([
                    {
                        "Ngày": pack["date_str"],
                        "Khoa": d["ten_khoa"],
                        "Số BS/KTV": d["total_docs"],
                        "Tổng ca": d["total_cases"],
                        "BS trùng": d["overlap_docs"],
                        "Cặp trùng": d["total_overlaps"],
                    }
                    for d in pack["depts"]
                ])
                st.download_button(
                    f"⬇️ Tải Excel chi tiết Bác sĩ ngày {pack['date_str']}",
                    data=_build_doctor_excel_bytes(day_sum, pack["ov"], pack["detail"], pack["dk5"], pack["dk6"]),
                    file_name=f"BacSi_{pack['cur_d'].strftime('%Y%m%d')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=f"dl_doc_day_{pack['cur_d'].strftime('%Y%m%d')}",
                )

    with tab_ov:
        if df_all_ov.empty:
            st.success(f"✅ Không phát hiện ca trùng giờ Bác sĩ nào từ **{tu_ngay.strftime('%d/%m/%Y')}** đến **{den_ngay.strftime('%d/%m/%Y')}**.")
        else:
            st.error(f"⚠️ Phát hiện **{total_ov:,}** cặp trùng giờ Bác sĩ (ĐK 1, ĐK 2, ĐK 4):")
            st.dataframe(df_all_ov, use_container_width=True, hide_index=True, height=480)

    with tab_tbl:
        if df_all_detail.empty:
            st.info("Không có lượt thực hiện nào trong khoảng thời gian đã chọn.")
        else:
            st.dataframe(df_all_detail, use_container_width=True, hide_index=True, height=480)
            st.download_button(
                "⬇️ Xuất Excel báo cáo Bác sĩ theo ngày",
                data=_build_doctor_excel_bytes(df_all_summary, df_all_ov, df_all_detail, df_all_dk5, df_all_dk6),
                file_name=f"BaoCao_BacSi_{tu_ngay.strftime('%Y%m%d')}_{den_ngay.strftime('%Y%m%d')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
