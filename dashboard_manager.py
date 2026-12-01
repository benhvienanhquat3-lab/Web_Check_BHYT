# -*- coding: utf-8 -*-
"""
dashboard_manager.py
=======================================================================
Module độc lập: Dashboard Điều hành & Đánh giá Chất lượng Hồ sơ BHYT
Dành cho Ban Giám đốc & Phòng KHTH / QLCL — Bệnh viện Đa khoa Anh Quất.
- Nhẹ, hiện đại, chống lag: dùng @st.cache_data trên RAM + HTML/CSS Flat UI
  (kết hợp Plotly nếu máy đã cài, tự động fallback HTML/CSS thuần nếu chưa).
- Tự động đồng bộ tiến độ "Đã sửa" trực tiếp từ SQLite (_th_notes.db).
- 4 tầng thông tin:
  1. 5 KPI Sức khỏe hồ sơ + Nhận định nhanh cho Lãnh đạo.
  2. Xu hướng lỗi theo ngày (Đã sửa vs Còn tồn) & Cơ cấu 6 Điều kiện.
  3. Top 10 Bác sĩ, Top 10 Mã máy, Top 10 DVKT sai nhiều nhất.
  4. Bảng xếp hạng trách nhiệm Khoa phòng + Xuất Excel Báo cáo Giao ban.
=======================================================================
"""

import os
import html
from io import BytesIO
from datetime import date, datetime

import pandas as pd
import streamlit as st

try:
    import plotly.graph_objects as go
    HAS_PLOTLY = True
except ImportError:
    HAS_PLOTLY = False

from checker import DK_COLUMNS, load_reference_data

DK_SHORT = {
    DK_COLUMNS[0]: ("ĐK 1: Trùng mốc giờ BS", "#D32F2F"),
    DK_COLUMNS[1]: ("ĐK 2: Công khám đè CLS", "#E64A19"),
    DK_COLUMNS[2]: ("ĐK 3: Trùng giờ Máy", "#F57C00"),
    DK_COLUMNS[3]: ("ĐK 4: Trùng khoảng CLS", "#7B1FA2"),
    DK_COLUMNS[4]: ("ĐK 5: Cấu hình BS/Máy/DV", "#0288D1"),
    DK_COLUMNS[5]: ("ĐK 6: Logic TG & Thiếu máy", "#00796B"),
}


# ======================= TIỆN ÍCH CHUẨN HÓA =======================
def _clean_str(val):
    s = str(val or "").strip()
    return "" if s.lower() in ("nan", "none", "nat") else s


def _parse_date_series(series):
    """Chuyển cột NGAY_TH_YL (dd/mm/yyyy hh:mm hoặc yyyymmdd...) sang datetime.date."""
    if series is None or series.empty:
        return pd.Series(dtype="object")
    s = series.fillna("").astype(str).str.strip()
    dt = pd.to_datetime(s, dayfirst=True, errors="coerce")
    return dt.dt.date


@st.cache_data(show_spinner=False)
def _load_dash_catalogs_cached(ref_path, mtime):
    catalogs, _ = load_reference_data(ref_path)
    return catalogs


def _get_dash_catalogs(ref_path):
    if not ref_path or not os.path.exists(ref_path):
        return {}
    try:
        return _load_dash_catalogs_cached(ref_path, os.path.getmtime(ref_path))
    except Exception:
        return {}


# ======================= CSS HIỆN ĐẠI (FLAT UI) =======================
def _inject_dashboard_css():
    st.markdown(
        """
        <style>
        .dash-hero-banner {
            background: linear-gradient(100deg, #0F172A 0%, #1E3A8A 65%, #1D4ED8 100%);
            color: #FFFFFF; border-radius: 12px; padding: 13px 18px;
            margin: 6px 0 10px 0;
            box-shadow: 0 4px 14px rgba(15, 23, 42, 0.14);
            display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
        }
        .dash-hero-title { font-size: 14px; font-weight: 700; letter-spacing: .2px; color: #F8FAFC; }
        .dash-hero-body { font-size: 12.8px; color: #E2E8F0; line-height: 1.45; margin-top: 3px; }
        .dash-pill {
            display: inline-block; padding: 2px 8px; border-radius: 999px;
            font-size: 11.5px; font-weight: 700; margin-right: 4px;
        }
        .dash-card {
            background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px;
            padding: 13px 15px; box-shadow: 0 1px 3px rgba(15,23,42,0.05);
            height: 100%;
        }
        .dash-card-hdr {
            display: flex; justify-content: space-between; align-items: center;
            margin-bottom: 10px; padding-bottom: 7px; border-bottom: 1px solid #F1F5F9;
        }
        .dash-card-title { font-size: 13.5px; font-weight: 700; color: #0F172A; }
        .dash-card-sub { font-size: 11px; color: #64748B; font-weight: 600; }
        .dash-kpi {
            background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 11px;
            padding: 10px 12px; box-shadow: 0 1px 3px rgba(15,23,42,0.04);
            position: relative; overflow: hidden;
        }
        .dash-kpi-lbl { font-size: 10.5px; font-weight: 700; color: #64748B; text-transform: uppercase; letter-spacing: .35px; }
        .dash-kpi-val { font-size: 22px; font-weight: 800; line-height: 1.2; margin-top: 2px; }
        .dash-kpi-sub { font-size: 11px; color: #64748B; margin-top: 2px; }
        .rank-row { margin-bottom: 8px; }
        .rank-top {
            display: flex; justify-content: space-between; align-items: baseline;
            font-size: 12px; margin-bottom: 3px; gap: 8px;
        }
        .rank-name {
            color: #0F172A; font-weight: 600;
            white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
            max-width: 78%;
        }
        .rank-meta { color: #64748B; font-size: 10.8px; font-weight: 500; }
        .rank-cnt { font-weight: 700; font-size: 12px; white-space: nowrap; }
        .rank-track {
            width: 100%; height: 7px; background: #F1F5F9; border-radius: 999px; overflow: hidden;
        }
        .rank-fill { height: 100%; border-radius: 999px; }
        </style>
        """,
        unsafe_allow_html=True,
    )


# ======================= XÂY DỰNG DỮ LIỆU TỔNG HỢP =======================
def _enrich_th_with_out(df_th, df_out, catalogs):
    """Nối thêm NGUOI_THUC_HIEN & MA_MAY từ df_out sang df_th theo cột Dòng (Output_Row)."""
    df = df_th.copy()
    if df.empty:
        df["_date"] = pd.Series(dtype="object")
        df["_bs_list"] = pd.Series(dtype="object")
        df["_ma_may"] = pd.Series(dtype="object")
        return df

    df["_date"] = _parse_date_series(df.get("NGAY_TH_YL"))
    row_to_bs = {}
    row_to_may = {}
    if df_out is not None and not df_out.empty and "Output_Row" in df_out.columns:
        out_sub = df_out[["Output_Row"] + [c for c in ("NGUOI_THUC_HIEN", "MA_MAY") if c in df_out.columns]].copy()
        for _, r in out_sub.iterrows():
            key = _clean_str(r.get("Output_Row"))
            if not key:
                continue
            if "NGUOI_THUC_HIEN" in out_sub.columns:
                row_to_bs[key] = _clean_str(r.get("NGUOI_THUC_HIEN"))
            if "MA_MAY" in out_sub.columns:
                row_to_may[key] = _clean_str(r.get("MA_MAY")).upper()

    dict_ten_bs = catalogs.get("dict_ten_bs", {})
    dict_may = catalogs.get("dict_may", {})
    dict_may_upper = {str(k).strip().upper(): v.get("ten_may", "") for k, v in dict_may.items()}

    bs_labels, may_labels = [], []
    for _, r in df.iterrows():
        dong = _clean_str(r.get("Dòng"))
        bs_raw = row_to_bs.get(dong, "")
        if bs_raw:
            parts = []
            for code in [c.strip() for c in bs_raw.split(";") if c.strip()]:
                ten = dict_ten_bs.get(code, "")
                parts.append(f"{ten} ({code})" if ten else code)
            bs_labels.append(parts)
        else:
            bs_labels.append([])

        mm = row_to_may.get(dong, "")
        if mm:
            ten_m = dict_may_upper.get(mm, "")
            may_labels.append(f"{mm} — {ten_m}" if ten_m and ten_m != "k có tên" else mm)
        else:
            may_labels.append("")

    df["_bs_list"] = bs_labels
    df["_ma_may"] = may_labels
    return df


def _render_rank_card(title, subtitle, items, bar_color, empty_msg="Không có lỗi phát sinh."):
    """Render card Top N bằng HTML/CSS phẳng cực nhẹ."""
    rows_html = ""
    if not items:
        rows_html = f"<div style='color:#15803D;font-size:12.5px;padding:18px 0;text-align:center;'>✅ {html.escape(empty_msg)}</div>"
    else:
        max_val = max(x["count"] for x in items) or 1
        for idx, it in enumerate(items, start=1):
            pct = max(4, int(round(it["count"] * 100 / max_val)))
            meta_txt = f" <span class='rank-meta'>• {html.escape(it['meta'])}</span>" if it.get("meta") else ""
            rows_html += (
                f"<div class='rank-row'>"
                f"  <div class='rank-top'>"
                f"    <span class='rank-name' title='{html.escape(it['label'])}'>{idx}. {html.escape(it['label'])}{meta_txt}</span>"
                f"    <span class='rank-cnt' style='color:{bar_color};'>{it['count']:,} lỗi</span>"
                f"  </div>"
                f"  <div class='rank-track'><div class='rank-fill' style='width:{pct}%;background:{bar_color};'></div></div>"
                f"</div>"
            )
    st.markdown(
        f"<div class='dash-card'>"
        f"  <div class='dash-card-hdr'>"
        f"    <div class='dash-card-title'>{html.escape(title)}</div>"
        f"    <div class='dash-card-sub'>{html.escape(subtitle)}</div>"
        f"  </div>"
        f"  {rows_html}"
        f"</div>",
        unsafe_allow_html=True,
    )


def _render_trend_chart(df_daily):
    """Biểu đồ cột chồng xu hướng lỗi theo ngày (Đã sửa vs Còn tồn)."""
    if df_daily.empty:
        st.info("Chưa có dữ liệu lỗi theo ngày trong khoảng thời gian đã chọn.")
        return

    if HAS_PLOTLY:
        fig = go.Figure()
        fig.add_trace(go.Bar(
            name="Còn tồn",
            x=df_daily["Ngày"],
            y=df_daily["Còn tồn"],
            marker_color="#EF4444",
            text=df_daily["Còn tồn"].apply(lambda v: str(v) if v > 0 else ""),
            textposition="inside",
        ))
        fig.add_trace(go.Bar(
            name="Đã sửa",
            x=df_daily["Ngày"],
            y=df_daily["Đã sửa"],
            marker_color="#10B981",
            text=df_daily["Đã sửa"].apply(lambda v: str(v) if v > 0 else ""),
            textposition="inside",
        ))
        fig.update_layout(
            barmode="stack",
            height=295,
            margin=dict(l=10, r=10, t=12, b=10),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
            xaxis=dict(title="", showgrid=False, tickangle=-25 if len(df_daily) > 10 else 0),
            yaxis=dict(title="Số lỗi", gridcolor="#F1F5F9", zerolinecolor="#E2E8F0"),
            font=dict(family="Segoe UI, Roboto, sans-serif", size=11.5, color="#334155"),
        )
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    else:
        st.bar_chart(df_daily.set_index("Ngày")[["Còn tồn", "Đã sửa"]], color=["#EF4444", "#10B981"], height=280)


def _build_executive_excel_bytes(df_dept, df_daily, df_top_bs, df_top_may, df_top_dvkt):
    """Xuất Excel Báo cáo Giao ban 5 sheet có định dạng chuyên nghiệp."""
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        sheets = [
            ("XepHang_Khoa", df_dept),
            ("XuHuong_TheoNgay", df_daily),
            ("Top_BacSi", df_top_bs),
            ("Top_May", df_top_may),
            ("Top_DVKT", df_top_dvkt),
        ]
        for s_name, s_df in sheets:
            (s_df if not s_df.empty else pd.DataFrame({"Ghi chú": ["Không có dữ liệu"]})).to_excel(
                writer, sheet_name=s_name, index=False
            )
        try:
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            hdr_fill = PatternFill("solid", fgColor="1E3A8A")
            hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
            thin = Side(border_style="thin", color="CBD5E1")
            border = Border(left=thin, right=thin, top=thin, bottom=thin)
            for ws in writer.book.worksheets:
                ws.freeze_panes = "A2"
                for cell in ws[1]:
                    cell.fill = hdr_fill
                    cell.font = hdr_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                    cell.border = border
                for col_cells in ws.columns:
                    max_len = max(len(str(c.value or "")) for c in col_cells)
                    ws.column_dimensions[col_cells[0].column_letter].width = min(max(max_len + 4, 12), 48)
        except Exception:
            pass
    buf.seek(0)
    return buf.getvalue()


# ======================= TRANG CHÍNH: DASHBOARD ĐIỀU HÀNH =======================
def page_dashboard(result, attach_notes_fn, ref_path=None):
    _inject_dashboard_css()

    if not result:
        st.info("ℹ️ Chưa có dữ liệu quét lỗi. Hãy nạp file Excel/XML ở Sidebar và bấm **🚀 Quét lỗi & Nạp Giường**.")
        return

    df_out = result.get("df_out", pd.DataFrame())
    df_th_raw = result.get("df_th", pd.DataFrame())
    df_th_notes = attach_notes_fn(df_th_raw) if attach_notes_fn else df_th_raw.copy()
    if "Đã sửa" not in df_th_notes.columns:
        df_th_notes["Đã sửa"] = False

    catalogs = _get_dash_catalogs(ref_path)
    df_th = _enrich_th_with_out(df_th_notes, df_out, catalogs)

    out_dates = _parse_date_series(df_out.get("NGAY_TH_YL")) if not df_out.empty else pd.Series(dtype="object")
    valid_dates = pd.concat([out_dates.dropna(), df_th["_date"].dropna()]) if not df_th.empty else out_dates.dropna()
    if not valid_dates.empty:
        min_d = valid_dates.min()
        max_d = valid_dates.max()
    else:
        min_d = max_d = date.today()

    khoa_opts = sorted([k for k in df_out["Khoa"].dropna().astype(str).str.strip().unique() if k]) if "Khoa" in df_out.columns else []

    if "dash_filter" not in st.session_state:
        st.session_state["dash_filter"] = {
            "tu_ngay": min_d,
            "den_ngay": max_d,
            "sel_khoa": [],
            "status": "Tất cả",
        }
    flt = st.session_state["dash_filter"]
    # Đảm bảo ngày mặc định luôn hợp lệ khi nạp file mới
    if flt["tu_ngay"] > max_d or flt["den_ngay"] < min_d:
        flt["tu_ngay"], flt["den_ngay"] = min_d, max_d

    with st.form("dash_filter_form", clear_on_submit=False):
        fc1, fc2, fc3, fc4, fc5 = st.columns([1.0, 1.0, 2.0, 1.2, 0.9], gap="small", vertical_alignment="bottom")
        with fc1:
            in_tu = st.date_input("Từ ngày", value=flt["tu_ngay"], format="DD/MM/YYYY")
        with fc2:
            in_den = st.date_input("Đến ngày", value=flt["den_ngay"], format="DD/MM/YYYY")
        with fc3:
            in_khoa = st.multiselect("Khoa phòng", options=khoa_opts, default=[x for x in flt["sel_khoa"] if x in khoa_opts], placeholder="Toàn bệnh viện...")
        with fc4:
            st_opts = ["Tất cả", "Đang điều trị", "Ra viện"]
            in_st = st.selectbox("Trạng thái BN", options=st_opts, index=st_opts.index(flt["status"]) if flt["status"] in st_opts else 0)
        with fc5:
            submitted = st.form_submit_button("📊 Cập nhật", type="primary", use_container_width=True)

        if submitted:
            st.session_state["dash_filter"] = {
                "tu_ngay": in_tu,
                "den_ngay": in_den,
                "sel_khoa": in_khoa,
                "status": in_st,
            }
            flt = st.session_state["dash_filter"]

    tu_ngay, den_ngay = flt["tu_ngay"], flt["den_ngay"]
    if tu_ngay > den_ngay:
        st.error("⚠️ 'Từ ngày' phải nhỏ hơn hoặc bằng 'Đến ngày'.")
        return

    # ----- LỌC DỮ LIỆU THEO KHOẢNG NGÀY, KHOA, TRẠNG THÁI -----
    df_out_flt = df_out.copy()
    if not df_out_flt.empty:
        df_out_flt["_date"] = out_dates
        m_out = df_out_flt["_date"].notna() & (df_out_flt["_date"] >= tu_ngay) & (df_out_flt["_date"] <= den_ngay)
        if flt["sel_khoa"] and "Khoa" in df_out_flt.columns:
            m_out = m_out & df_out_flt["Khoa"].isin(flt["sel_khoa"])
        if flt["status"] != "Tất cả" and "Trạng thái" in df_out_flt.columns:
            m_out = m_out & (df_out_flt["Trạng thái"] == flt["status"])
        df_out_flt = df_out_flt[m_out]

    df_err = df_th.copy()
    if not df_err.empty:
        m_err = df_err["_date"].notna() & (df_err["_date"] >= tu_ngay) & (df_err["_date"] <= den_ngay)
        if flt["sel_khoa"] and "Khoa" in df_err.columns:
            m_err = m_err & df_err["Khoa"].isin(flt["sel_khoa"])
        if flt["status"] != "Tất cả" and "Trạng thái" in df_err.columns:
            m_err = m_err & (df_err["Trạng thái"] == flt["status"])
        df_err = df_err[m_err]

    total_rows = len(df_out_flt)
    total_err = len(df_err)
    done_err = int(df_err["Đã sửa"].astype(bool).sum()) if not df_err.empty else 0
    remain_err = total_err - done_err
    err_rate = (total_err * 100.0 / total_rows) if total_rows > 0 else 0.0
    fix_rate = (done_err * 100.0 / total_err) if total_err > 0 else 100.0

    # ----- TÍNH TOP ĐIỂM NÓNG (BS, MÁY, DVKT, KHOA) -----
    # 1. Top Bác sĩ
    bs_rows = []
    if not df_err.empty:
        bs_counts = {}
        bs_dk_map = {}
        for _, r in df_err.iterrows():
            dk_tag = str(r.get("Loại lỗi", ""))[:4]
            for bs_lbl in r["_bs_list"]:
                bs_counts[bs_lbl] = bs_counts.get(bs_lbl, 0) + 1
                bs_dk_map.setdefault(bs_lbl, set()).add(dk_tag)
        for lbl, cnt in sorted(bs_counts.items(), key=lambda x: (-x[1], x[0]))[:10]:
            bs_rows.append({"label": lbl, "count": cnt, "meta": ", ".join(sorted(bs_dk_map[lbl]))})
    df_top_bs = pd.DataFrame([{"Bác sĩ / KTV": x["label"], "Số lỗi": x["count"], "Nhóm lỗi": x["meta"]} for x in bs_rows])

    # 2. Top Mã máy (ưu tiên ĐK 3 & ĐK 5 máy, hoặc mọi lỗi có gắn MA_MAY)
    may_rows = []
    if not df_err.empty:
        df_m_err = df_err[df_err["_ma_may"] != ""]
        if not df_m_err.empty:
            m_counts = df_m_err.groupby("_ma_may").size().sort_values(ascending=False).head(10)
            for lbl, cnt in m_counts.items():
                dks = sorted(df_m_err[df_m_err["_ma_may"] == lbl]["Loại lỗi"].astype(str).str[:4].unique().tolist())
                may_rows.append({"label": lbl, "count": int(cnt), "meta": ", ".join(dks)})
    df_top_may = pd.DataFrame([{"Mã máy": x["label"], "Số lỗi": x["count"], "Nhóm lỗi": x["meta"]} for x in may_rows])

    # 3. Top DVKT
    dv_rows = []
    if not df_err.empty and "Tên dịch vụ" in df_err.columns:
        dv_sub = df_err[df_err["Tên dịch vụ"].astype(str).str.strip() != ""]
        if not dv_sub.empty:
            dv_counts = dv_sub.groupby("Tên dịch vụ").size().sort_values(ascending=False).head(10)
            for lbl, cnt in dv_counts.items():
                dks = sorted(dv_sub[dv_sub["Tên dịch vụ"] == lbl]["Loại lỗi"].astype(str).str[:4].unique().tolist())
                dv_rows.append({"label": lbl, "count": int(cnt), "meta": ", ".join(dks)})
    df_top_dvkt = pd.DataFrame([{"Tên dịch vụ kỹ thuật": x["label"], "Số lỗi": x["count"], "Nhóm lỗi": x["meta"]} for x in dv_rows])

    # 4. Bảng xếp hạng Khoa phòng
    dept_list = []
    all_khoas = sorted(
        set(df_out_flt["Khoa"].dropna().astype(str).str.strip().tolist() if "Khoa" in df_out_flt.columns else [])
        | set(df_err["Khoa"].dropna().astype(str).str.strip().tolist() if "Khoa" in df_err.columns else [])
    )
    all_khoas = [k for k in all_khoas if k]
    for kh in all_khoas:
        n_q = int((df_out_flt["Khoa"] == kh).sum()) if "Khoa" in df_out_flt.columns else 0
        sub_e = df_err[df_err["Khoa"] == kh] if "Khoa" in df_err.columns else pd.DataFrame()
        n_e = len(sub_e)
        if n_e == 0 and n_q == 0:
            continue
        n_done = int(sub_e["Đã sửa"].astype(bool).sum()) if not sub_e.empty else 0
        n_rem = n_e - n_done
        row_d = {
            "Khoa phòng": kh,
            "Dòng quét": n_q,
            "Tổng lỗi": n_e,
            "Tỷ lệ lỗi (%)": round(n_e * 100.0 / n_q, 2) if n_q > 0 else 0.0,
            "Đã sửa": n_done,
            "Còn tồn": n_rem,
            "Tiến độ (%)": round(n_done * 100.0 / n_e, 1) if n_e > 0 else 100.0,
        }
        for i_dk, col_dk in enumerate(DK_COLUMNS, start=1):
            row_d[f"ĐK {i_dk}"] = int((sub_e["Loại lỗi"] == col_dk).sum()) if not sub_e.empty else 0
        dept_list.append(row_d)
    df_dept = pd.DataFrame(dept_list)
    if not df_dept.empty:
        df_dept = df_dept.sort_values(by=["Còn tồn", "Tổng lỗi", "Khoa phòng"], ascending=[False, False, True]).reset_index(drop=True)

    # ----- TẦNG 0: BANNER NHẬN ĐỊNH NHANH CHO LÃNH ĐẠO -----
    scope_txt = f"{tu_ngay.strftime('%d/%m/%Y')} → {den_ngay.strftime('%d/%m/%Y')}"
    if total_err == 0:
        verdict_html = f"✅ Hồ sơ trong giai đoạn <b>{scope_txt}</b> hoàn toàn sạch lỗi (0 lỗi / {total_rows:,} dòng dịch vụ)."
    else:
        top_k_txt = f"{df_dept.iloc[0]['Khoa phòng']} ({df_dept.iloc[0]['Còn tồn']} tồn)" if not df_dept.empty else "—"
        top_bs_txt = f"{bs_rows[0]['label']} ({bs_rows[0]['count']})" if bs_rows else "—"
        top_dv_txt = f"{dv_rows[0]['label']} ({dv_rows[0]['count']})" if dv_rows else "—"
        verdict_html = (
            f"Giai đoạn <b>{scope_txt}</b> ghi nhận <b>{total_err:,} lỗi</b> ({err_rate:.2f}% dòng dịch vụ), "
            f"đã khắc phục <b>{fix_rate:.1f}%</b> (còn tồn <b>{remain_err:,}</b>).<br>"
            f"<span class='dash-pill' style='background:#DC2626;color:#FFF;'>🏥 Khoa nóng nhất: {html.escape(top_k_txt)}</span>"
            f"<span class='dash-pill' style='background:#EA580C;color:#FFF;'>👨‍⚕️ BS nhiều lỗi nhất: {html.escape(top_bs_txt)}</span>"
            f"<span class='dash-pill' style='background:#7C3AED;color:#FFF;'>🩺 DVKT nóng nhất: {html.escape(top_dv_txt)}</span>"
        )

    st.markdown(
        f"<div class='dash-hero-banner'>"
        f"  <div>"
        f"    <div class='dash-hero-title'>📊 TỔNG QUAN ĐIỀU HÀNH CHẤT LƯỢNG HỒ SƠ BHYT</div>"
        f"    <div class='dash-hero-body'>{verdict_html}</div>"
        f"  </div>"
        f"</div>",
        unsafe_allow_html=True,
    )

    # ----- TẦNG 1: 5 KPI SỨC KHỎE HỒ SƠ -----
    k1, k2, k3, k4, k5 = st.columns(5, gap="small")
    kpi_cards = [
        (k1, "Tổng dòng quét", f"{total_rows:,}", f"Từ {tu_ngay.strftime('%d/%m')} đến {den_ngay.strftime('%d/%m')}", "#1565C0"),
        (k2, "Tổng lỗi phát sinh", f"{total_err:,}", f"Trung bình {total_err / max(1, (den_ngay - tu_ngay).days + 1):.1f} lỗi/ngày", "#DC2626" if total_err else "#15803D"),
        (k3, "Tỷ lệ lỗi hồ sơ", f"{err_rate:.2f}%", "Mục tiêu an toàn < 1.0%", "#EA580C" if err_rate >= 1.0 else "#15803D"),
        (k4, "Tiến độ đã sửa", f"{fix_rate:.1f}%", f"Đã xử lý {done_err:,} / {total_err:,} lỗi", "#10B981" if fix_rate >= 80 else "#D97706"),
        (k5, "Lỗi còn tồn", f"{remain_err:,}", "Cần khoa phòng hoàn tất", "#B91C1C" if remain_err > 0 else "#15803D"),
    ]
    for col, lbl, val, sub, color in kpi_cards:
        col.markdown(
            f"<div class='dash-kpi' style='border-top:3px solid {color};'>"
            f"  <div class='dash-kpi-lbl'>{lbl}</div>"
            f"  <div class='dash-kpi-val' style='color:{color};'>{val}</div>"
            f"  <div class='dash-kpi-sub'>{sub}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

    # ----- TẦNG 2: XU HƯỚNG THEO NGÀY & CƠ CẤU 6 ĐIỀU KIỆN -----
    daily_rows = []
    if not df_err.empty:
        for d_val, grp in df_err.groupby("_date", sort=True):
            n_t = len(grp)
            n_d = int(grp["Đã sửa"].astype(bool).sum())
            daily_rows.append({
                "Ngày": d_val.strftime("%d/%m"),
                "Ngày đầy đủ": d_val.strftime("%d/%m/%Y"),
                "Tổng lỗi": n_t,
                "Đã sửa": n_d,
                "Còn tồn": n_t - n_d,
            })
    df_daily = pd.DataFrame(daily_rows)

    c_left, c_right = st.columns([1.45, 1.0], gap="small")
    with c_left:
        st.markdown(
            "<div class='dash-card'><div class='dash-card-hdr'>"
            "<div class='dash-card-title'>📈 Xu hướng lỗi theo từng ngày (Còn tồn vs Đã sửa)</div>"
            f"<div class='dash-card-sub'>{len(df_daily)} ngày có lỗi</div>"
            "</div>",
            unsafe_allow_html=True,
        )
        _render_trend_chart(df_daily)
        st.markdown("</div>", unsafe_allow_html=True)

    with c_right:
        dk_html = ""
        max_dk = 1
        dk_counts = []
        for col_dk in DK_COLUMNS:
            cnt = int((df_err["Loại lỗi"] == col_dk).sum()) if not df_err.empty else 0
            dk_counts.append((col_dk, cnt))
            if cnt > max_dk:
                max_dk = cnt
        for col_dk, cnt in dk_counts:
            short_lbl, clr = DK_SHORT[col_dk]
            pct_share = (cnt * 100.0 / total_err) if total_err > 0 else 0.0
            bar_w = int(round(cnt * 100.0 / max_dk)) if cnt > 0 else 0
            dk_html += (
                f"<div class='rank-row'>"
                f"  <div class='rank-top'>"
                f"    <span class='rank-name'>{html.escape(short_lbl)}</span>"
                f"    <span class='rank-cnt' style='color:{clr};'>{cnt:,} <span class='rank-meta'>({pct_share:.1f}%)</span></span>"
                f"  </div>"
                f"  <div class='rank-track'><div class='rank-fill' style='width:{bar_w}%;background:{clr};'></div></div>"
                f"</div>"
            )
        st.markdown(
            f"<div class='dash-card'>"
            f"  <div class='dash-card-hdr'>"
            f"    <div class='dash-card-title'>🎯 Cơ cấu lỗi theo 6 Điều kiện</div>"
            f"    <div class='dash-card-sub'>Tổng: {total_err:,} lỗi</div>"
            f"  </div>"
            f"  {dk_html}"
            f"</div>",
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height:10px;'></div>", unsafe_allow_html=True)

    # ----- TẦNG 3: 3 BẢNG TOP ĐIỂM NÓNG (BS - MÁY - DVKT) -----
    t1, t2, t3 = st.columns(3, gap="small")
    with t1:
        _render_rank_card("👨‍⚕️ Top 10 Bác sĩ / KTV sai nhiều nhất", "Gộp ĐK 1, 2, 4, 5, 6", bs_rows, "#DC2626", "Không có BS nào phát sinh lỗi.")
    with t2:
        _render_rank_card("🖥️ Top 10 Mã máy sai nhiều nhất", "Trùng giờ & Ngoài Cổng", may_rows, "#EA580C", "Không có máy nào phát sinh lỗi.")
    with t3:
        _render_rank_card("🩺 Top 10 DVKT sai nhiều nhất", "Theo tên dịch vụ", dv_rows, "#7C3AED", "Không có DVKT nào phát sinh lỗi.")

    st.markdown("<div style='height:10px;'></div>", unsafe_allow_html=True)

    # ----- TẦNG 4: BẢNG XẾP HẠNG TRÁCH NHIỆM KHOA PHÒNG + XUẤT EXCEL GIAO BAN -----
    h_col, b_col = st.columns([3.2, 1.0], vertical_alignment="center")
    with h_col:
        st.markdown("<div class='section-title'>🏥 Bảng xếp hạng chất lượng & Tiến độ khắc phục theo Khoa phòng</div>", unsafe_allow_html=True)
    with b_col:
        st.download_button(
            "⬇️ Xuất Excel Báo cáo Giao ban",
            data=_build_executive_excel_bytes(df_dept, df_daily, df_top_bs, df_top_may, df_top_dvkt),
            file_name=f"BaoCao_GiaoBan_BHYT_{tu_ngay.strftime('%Y%m%d')}_{den_ngay.strftime('%Y%m%d')}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

    if df_dept.empty:
        st.info("Chưa có dữ liệu Khoa phòng trong khoảng thời gian đã chọn.")
    else:
        st.dataframe(
            df_dept,
            use_container_width=True,
            hide_index=True,
            height=min(420, 42 + 35 * len(df_dept)),
            column_config={
                "Tiến độ (%)": st.column_config.ProgressColumn(
                    "Tiến độ (%)",
                    format="%.1f%%",
                    min_value=0,
                    max_value=100,
                ),
                "Tỷ lệ lỗi (%)": st.column_config.NumberColumn("Tỷ lệ lỗi (%)", format="%.2f%%"),
            },
        )
