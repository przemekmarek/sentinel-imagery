"""
Sentinel-2 batch downloader (Copernicus Data Space Ecosystem) - Streamlit app.

Finds all Sentinel-2 L2A acquisitions over an AOI within a date range and
cloud-cover threshold, then downloads one true-colour GeoTIFF per date,
named <foldername>_<date>.tif in a single flat folder.

Run locally:
    streamlit run app.py

Optional: put credentials in .streamlit/secrets.toml to pre-fill the form:
    SH_CLIENT_ID = "..."
    SH_CLIENT_SECRET = "..."
"""

import datetime as dt
import io
import zipfile
from pathlib import Path

import streamlit as st
from sentinelhub import (
    CRS,
    BBox,
    DataCollection,
    MimeType,
    SentinelHubCatalog,
    SentinelHubRequest,
    SHConfig,
    bbox_to_dimensions,
)

# ------------------------------------------------------------------ helpers

EVALSCRIPT = """
//VERSION=3
function setup() {
  return {
    input: [{ bands: ["B02", "B03", "B04"], units: "REFLECTANCE" }],
    output: { bands: 3, sampleType: "AUTO" }
  };
}
function evaluatePixel(s) {
  return [2.5 * s.B04, 2.5 * s.B03, 2.5 * s.B02];
}
"""

MAX_API_PX = 2500


def make_config(client_id: str, client_secret: str) -> SHConfig:
    config = SHConfig()
    config.sh_client_id = client_id.strip()
    config.sh_client_secret = client_secret.strip()
    config.sh_base_url = "https://sh.dataspace.copernicus.eu"
    config.sh_token_url = (
        "https://identity.dataspace.copernicus.eu/"
        "auth/realms/CDSE/protocol/openid-connect/token"
    )
    return config


def s2_collection(config: SHConfig) -> DataCollection:
    return DataCollection.SENTINEL2_L2A.define_from(
        "s2l2a_cdse", service_url=config.sh_base_url
    )


def search_dates(config, bbox, time_range, max_cloud_pct):
    """Return {date_str: lowest tile cloud cover} for qualifying acquisitions."""
    catalog = SentinelHubCatalog(config=config)
    search = catalog.search(
        s2_collection(config),
        bbox=bbox,
        time=time_range,
        filter=f"eo:cloud_cover < {max_cloud_pct}",
        fields={
            "include": ["id", "properties.datetime", "properties.eo:cloud_cover"],
            "exclude": [],
        },
    )
    dates = {}
    for item in search:
        d = item["properties"]["datetime"][:10]
        cc = item["properties"]["eo:cloud_cover"]
        dates[d] = min(cc, dates.get(d, 101.0))
    return dates


def fetch_tiff_bytes(config, bbox, size, date_str, max_cloud_pct) -> bytes:
    """Fetch one date and return the raw (georeferenced) GeoTIFF bytes."""
    request = SentinelHubRequest(
        evalscript=EVALSCRIPT,
        input_data=[
            SentinelHubRequest.input_data(
                data_collection=s2_collection(config),
                time_interval=(date_str, date_str),
                mosaicking_order="leastCC",
                maxcc=max_cloud_pct / 100,
            )
        ],
        responses=[SentinelHubRequest.output_response("default", MimeType.TIFF)],
        bbox=bbox,
        size=size,
        config=config,
    )
    return request.get_data(decode_data=False)[0].content


# ---------------------------------------------------------------------- UI

st.set_page_config(page_title="S2 batch downloader", page_icon="🛰️", layout="wide")
st.title("🛰️ Sentinel-2 batch downloader")
st.caption(
    "Downloads one true-colour GeoTIFF per acquisition date over an AOI from the "
    "Copernicus Data Space Ecosystem — the scripted equivalent of stepping "
    "through dates in the Copernicus Browser."
)

if "found" not in st.session_state:
    st.session_state.found = {}

with st.sidebar:
    st.header("Credentials")
    st.markdown(
        "Get an OAuth **Client ID / Secret** (one-time setup):\n"
        "- [How to register an OAuth client]"
        "(https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Overview/Authentication.html#registering-oauth-client)\n"
        "- [Create it here — SH Dashboard → Account settings]"
        "(https://shapps.dataspace.copernicus.eu/dashboard/#/account/settings)\n\n"
        "The secret is shown **only once** when created."
    )
    try:  # pre-fill from .streamlit/secrets.toml if present
        default_id = st.secrets.get("SH_CLIENT_ID", "")
        default_secret = st.secrets.get("SH_CLIENT_SECRET", "")
    except Exception:  # no secrets file - fine
        default_id, default_secret = "", ""
    client_id = st.text_input("Client ID", value=default_id)
    client_secret = st.text_input(
        "Client secret", value=default_secret, type="password"
    )

    st.header("Area of interest (WGS84)")
    c1, c2 = st.columns(2)
    lon_min = c1.number_input("Lon min (W)", value=-3.9922, format="%.4f")
    lon_max = c2.number_input("Lon max (E)", value=-3.8437, format="%.4f")
    lat_min = c1.number_input("Lat min (S)", value=55.5356, format="%.4f")
    lat_max = c2.number_input("Lat max (N)", value=55.6020, format="%.4f")

    st.header("Time range and filters")
    d1, d2 = st.columns(2)
    date_from = d1.date_input("Date from", value=dt.date(2023, 1, 1))
    date_to = d2.date_input("Date to", value=dt.date(2026, 6, 10))
    max_cloud = st.slider("Max cloud cover (%)", 5, 100, 20, step=5,
                          help="Per Sentinel-2 tile (110 km), like the Browser "
                               "slider. Over Scotland, 50-60% is often wiser.")
    resolution = st.selectbox("Resolution (m)", [10, 20, 60], index=0)

    st.header("Output")
    out_folder = st.text_input("Download folder", value="s2_downloads",
                               help="Files are named <foldername>_<date>.tif")


def get_inputs():
    bbox = BBox(bbox=(lon_min, lat_min, lon_max, lat_max), crs=CRS.WGS84)
    size = bbox_to_dimensions(bbox, resolution=resolution)
    config = make_config(client_id, client_secret)
    return config, bbox, size


# ---- main panel ----

bbox_probe = BBox(bbox=(lon_min, lat_min, lon_max, lat_max), crs=CRS.WGS84)
size_probe = bbox_to_dimensions(bbox_probe, resolution=resolution)
ok_size = max(size_probe) <= MAX_API_PX
st.markdown(
    f"**Image size:** {size_probe[0]} × {size_probe[1]} px at {resolution} m "
    + ("✅" if ok_size else f"❌ exceeds the {MAX_API_PX} px API limit — "
                            "coarsen the resolution or shrink the AOI")
)

col_search, col_dl = st.columns(2)

if col_search.button("🔍 Search dates", type="primary",
                     disabled=not (client_id and client_secret and ok_size)):
    try:
        config, bbox, size = get_inputs()
        with st.spinner("Searching catalogue..."):
            st.session_state.found = search_dates(
                config, bbox,
                (date_from.isoformat(), date_to.isoformat()),
                max_cloud,
            )
        if not st.session_state.found:
            st.warning("No acquisitions matched — try a higher cloud threshold.")
    except Exception as exc:
        st.session_state.found = {}
        st.error(f"Search failed: {exc}")

found = st.session_state.found
if found:
    st.success(f"{len(found)} dates with tile cloud cover < {max_cloud}% "
               "(search is free; download uses processing units)")
    st.dataframe(
        {"date": sorted(found), "cloud cover %": [round(found[d], 1) for d in sorted(found)]},
        height=min(38 * len(found) + 40, 300),
        use_container_width=True,
    )

    if col_dl.button(f"⬇️ Download all {len(found)} images"):
        try:
            config, bbox, size = get_inputs()
            out_dir = Path(out_folder)
            out_dir.mkdir(parents=True, exist_ok=True)
            prefix = out_dir.name

            progress = st.progress(0.0)
            status = st.empty()
            done, skipped = 0, 0
            n = len(found)
            for i, d in enumerate(sorted(found), 1):
                out_file = out_dir / f"{prefix}_{d}.tif"
                if out_file.exists():
                    skipped += 1
                else:
                    status.text(f"[{i}/{n}] downloading {out_file.name} ...")
                    out_file.write_bytes(
                        fetch_tiff_bytes(config, bbox, size, d, max_cloud)
                    )
                    done += 1
                progress.progress(i / n)
            status.text("")
            st.success(f"Finished: {done} downloaded, {skipped} already present, "
                       f"in `{out_dir.resolve()}`")

            # ZIP export - handy when the app runs on Streamlit Cloud, where
            # the folder above lives on the server, not your machine.
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for f in sorted(out_dir.glob(f"{prefix}_*.tif")):
                    zf.write(f, arcname=f.name)
            st.download_button(
                "💾 Download everything as ZIP",
                data=buf.getvalue(),
                file_name=f"{prefix}_geotiffs.zip",
                mime="application/zip",
            )
        except Exception as exc:
            st.error(f"Download failed: {exc}")

st.divider()
st.caption(
    "Notes: the cloud filter is per Sentinel-2 tile, not per AOI. Search is free; "
    "each downloaded image consumes Sentinel Hub processing units from the free "
    "monthly CDSE allowance. Re-running a download skips files already on disk. "
    "Outputs are georeferenced GeoTIFFs — sort by filename in QGIS for a "
    "chronological stack."
)
