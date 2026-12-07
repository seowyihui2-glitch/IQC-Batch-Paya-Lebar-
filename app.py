import streamlit as st
import requests
import base64
import json
import time
import pandas as pd

st.set_page_config(page_title="IQC Batch & Document Management System", layout="wide")

GEMINI_API_KEY = st.secrets.get("GEMINI_API_KEY", "")
SHEET_URL = st.secrets.get("SHEET_API_URL", "")
SHEET_TOKEN = st.secrets.get("SHEET_API_TOKEN", "")
MODELS = ["gemini-flash-lite-latest", "gemini-flash-latest", "gemini-3.8-flash"]
DOC_TYPES = ["Normal", "PSPE", "PSPM"]

PROTO_HELP = "Yes = batch number from the PC26P sequence."
DOC_HELP = "PSPE/PSPM use PS26P numbers. Normal uses PS or PC depending on the OP."
EXTRACT_PROMPT = "Extract the AWB, Control Number, and OP (Operator) from this document. Return strictly in JSON format with keys: 'awb', 'control_number', and 'op'."


# --- Google Sheet API ---
def call_sheet(action, **fields):
    payload = {"token": SHEET_TOKEN, "action": action, **fields}
    r = requests.post(SHEET_URL, json=payload, timeout=(10, 60))
    try:
        res = r.json()
    except ValueError:
        raise Exception("Sheet API did not return JSON. Check the deployment is set to Anyone and the URL ends in /exec.")
    if not res.get("ok"):
        raise Exception(res.get("error", "Unknown sheet error"))
    return res


# --- Gemini extraction ---
def extract_document_data(file_bytes, mime_type):
    base64_data = base64.b64encode(file_bytes).decode("utf-8")
    payload = {
        "contents": [{"parts": [
            {"text": EXTRACT_PROMPT},
            {"inline_data": {"mime_type": mime_type, "data": base64_data}},
        ]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    errors = []
    for _ in range(2):
        for model in MODELS:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                r = requests.post(url, json=payload,
                                  headers={"x-goog-api-key": GEMINI_API_KEY},
                                  timeout=(5, 20))
            except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError) as e:
                errors.append(f"{model}: {type(e).__name__}")
                continue
            if r.status_code == 200:
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            if r.status_code in (404, 429, 500, 503):
                errors.append(f"{model}: {r.status_code}")
                continue
            raise Exception(f"API Error {r.status_code}: {r.text}")
        time.sleep(2)
    raise Exception("All models failed: " + "; ".join(errors))


# --- UI ---
st.title("📦 ST Engineering IQC Automated Batch Generator")
st.markdown("Upload receiving documentation to extract details via Gemini and assign sequential batch numbers.")

st.sidebar.markdown("### 👤 Your name")
user = st.sidebar.text_input("Processed by", key="user_name").strip()
st.sidebar.markdown("### ⚙️ Status")
if GEMINI_API_KEY:
    st.sidebar.success("🟢 Gemini key loaded")
else:
    st.sidebar.error("🔴 No Gemini key")
if SHEET_URL and SHEET_TOKEN:
    st.sidebar.success("🟢 Sheet connected")
else:
    st.sidebar.error("🔴 No sheet URL/token")

uploaded_file = st.file_uploader("Upload Delivery Document / Invoice (Image/PDF)",
                                 type=["jpg", "jpeg", "png", "pdf"])

if uploaded_file is not None:
    file_bytes = uploaded_file.read()
    mime_type = uploaded_file.type or "image/jpeg"

    if mime_type.startswith("image/"):
        st.image(file_bytes, caption="Uploaded Document Preview", use_container_width=True)
    else:
        st.info(f"Uploaded: {uploaded_file.name} (PDF preview not shown)")

    proto_answer = st.radio("Is this a customer prototype?", ["No", "Yes"],
                            horizontal=True, help=PROTO_HELP)
    is_proto = proto_answer == "Yes"

    doc_type = st.radio("Document type", DOC_TYPES, horizontal=True,
                        help=DOC_HELP, disabled=is_proto)

    line_count = st.number_input("Number of line items on this invoice",
                                 min_value=1, max_value=200, value=1, step=1,
                                 help="Each line item gets its own batch number.")
    allow_repeat = st.checkbox("Allow processing a label that is already logged")

    confirm_ok = True
    if is_proto:
        doc_type_final = "Prototype"
        st.warning("Customer prototype: this will use the next PC26P batch number.")
        confirm_ok = st.checkbox("Confirm this is a customer prototype")
    else:
        doc_type_final = doc_type
        if doc_type in ("PSPE", "PSPM"):
            st.warning(f"This will use the next PS26P batch number for {doc_type}.")
            confirm_ok = st.checkbox(f"Confirm this document is {doc_type}")

    if st.button("🚀 Process Document & Assign Batch Numbers", disabled=not confirm_ok):
        if not user:
            st.error("Please enter your name in the sidebar first.")
        else:
            with st.spinner("Analyzing document and assigning batch numbers..."):
                try:
                    data = json.loads(extract_document_data(file_bytes, mime_type))
                    awb = str(data.get("awb", "N/A"))
                    control_no = str(data.get("control_number", "N/A"))
                    op = str(data.get("op", "SASCO")).strip()

                    prev = call_sheet("find", awb=awb, control_no=control_no)["batch_range"]
                    if prev and not allow_repeat:
                        st.warning(f"This label (Control No {control_no}, AWB {awb}) is already logged as {prev}. Tick the box above if you really want new numbers.")
                    else:
                        if doc_type_final == "Prototype":
                            prefix = "PC"
                        elif doc_type_final in ("PSPE", "PSPM"):
                            prefix = "PS"
                        else:
                            prefix = "PS" if op.upper() == "SASCO" else "PC"
                        folder = "SASCO B/N" if prefix == "PS" else "CUSTOMER B/N"
                        res = call_sheet("issue", prefix=prefix, n=int(line_count),
                                         awb=awb, control_no=control_no, op=op,
                                         folder=folder, user=user, doc_type=doc_type_final)
                        st.success(f"Successfully processed {len(res['numbers'])} line item(s)!")
                        st.info(f"**Assigned Batch Numbers:** {res['batch_range']}")
                        st.write(f"📋 **AWB:** {awb} | **Control No:** {control_no} | **OP:** {op} | **Type:** {doc_type_final}")
                        st.write(f"📁 **Folder:** `{folder}`")
                except Exception as e:
                    st.error(f"An error occurred during processing: {e}")
                    st.caption("If this was a timeout, check the Google Sheet before trying again; the numbers may already have been issued.")

# --- Live log ---
st.markdown("---")
st.subheader("📋 Centralized IQC Batch Log")


@st.fragment(run_every=15)
def show_log():
    try:
        rows = call_sheet("list")["rows"]
    except Exception as e:
        st.warning(f"Could not load the log: {e}")
        return

    cols = ["Date/Time", "Batch Number", "Line Items", "AWB", "Control No", "OP",
            "Folder", "Processed By", "Doc Type"]
    rows = [(list(r) + [""] * len(cols))[:len(cols)] for r in rows]
    df = pd.DataFrame(rows, columns=cols)

    q = st.text_input("🔎 Search (batch number, AWB, control no, name)", key="log_search").strip()
    if q:
        mask = df.astype(str).apply(lambda c: c.str.contains(q, case=False, na=False)).any(axis=1)
        df = df[mask]

    bn = df["Batch Number"].astype(str)
    ps26p = bn.str.startswith("PS26P")
    pc26p = bn.str.startswith("PC26P")
    views = [
        ("All", df, "all"),
        ("PS (Normal)", df[bn.str.startswith("PS") & ~ps26p], "ps"),
        ("PC (Customer)", df[bn.str.startswith("PC") & ~pc26p], "pc"),
        ("PSPE / PSPM", df[ps26p], "pspe_pspm"),
        ("Prototype (PC26P)", df[pc26p], "prototype"),
    ]
    for tab, (label, view, key) in zip(st.tabs([v[0] for v in views]), views):
        with tab:
            if view.empty:
                st.info("No matching batches.")
            else:
                st.dataframe(view, use_container_width=True, hide_index=True)
                st.download_button("⬇️ Download CSV", view.to_csv(index=False).encode("utf-8"),
                                   file_name=f"iqc_batch_log_{key}.csv",
                                   mime="text/csv", key=f"dl_{key}")
    st.caption("Shows the newest 500 documents. The Google Sheet has the full history.")


show_log()