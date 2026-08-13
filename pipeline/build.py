#!/usr/bin/env python3
"""
County-to-County Migration — pipeline.

Downloads IRS SOI county-to-county migration data (2010–2011 tax years),
parses per-state inflow/outflow XLS files, and builds static-site shards:
  - letter-sharded county search index
  - MD5-keyed county detail shards (top origin/destination counties)
  - per-state county rankings by net migration
  - proximity shards (county centroids from neighborhood-health)

Data: IRS county1011.zip (~13MB), 102 per-state XLS files.
~200K county-to-county inflow pairs + ~200K outflow pairs.
Money amounts are in thousands of dollars.
Data covers tax years 2010–2011 (filed in 2011–2012).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(line_buffering=True)

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent
RAW_DIR = Path("/tmp/irs-migration")
SITE_DIR = PROJECT_DIR / "site"
DATA_DIR = SITE_DIR / "data"
DETAIL_DIR = DATA_DIR / "details"
SEARCH_DIR = DATA_DIR / "search"
STATE_DIR = DATA_DIR / "states"
PROX_DIR = DATA_DIR / "proximity"

ZIP_URL = "https://www.irs.gov/pub/irs-soi/county1011.zip"
ZIP_PATH = RAW_DIR / "county1011.zip"

NUM_DETAIL_SHARDS = 256

# Add bundled xlrd to path, or download if missing
sys.path.insert(0, str(SCRIPT_DIR))
XLDF_DIR = SCRIPT_DIR / "xlrd"
if not XLDF_DIR.exists():
    print("  xlrd not found — downloading...")
    import tarfile, tempfile, urllib.request
    XLDF_URL = "https://files.pythonhosted.org/packages/source/x/xlrd/xlrd-2.0.2.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        tgz_path = Path(tmp) / "xlrd.tar.gz"
        urllib.request.urlretrieve(XLDF_URL, tgz_path)
        with tarfile.open(tgz_path) as tf:
            tf.extractall(tmp)
        # Copy xlrd package to pipeline directory
        src = Path(tmp) / "xlrd-2.0.2" / "xlrd"
        import shutil
        shutil.copytree(str(src), str(XLDF_DIR))
    print("  xlrd downloaded and installed")
try:
    import xlrd
except ImportError:
    # If xlrd dir exists but import fails, try with explicit path
    sys.path.insert(0, str(XLDF_DIR))

# --- FIPS/State name mappings ---
FIPS_TO_STATE = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA",
    "08": "CO", "09": "CT", "10": "DE", "11": "DC", "12": "FL",
    "13": "GA", "15": "HI", "16": "ID", "17": "IL", "18": "IN",
    "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME",
    "24": "MD", "25": "MA", "26": "MI", "27": "MN", "28": "MS",
    "29": "MO", "30": "MT", "31": "NE", "32": "NV", "33": "NH",
    "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND",
    "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI",
    "45": "SC", "46": "SD", "47": "TN", "48": "TX", "49": "UT",
    "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI",
    "56": "WY",
}

STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana",
    "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "PR": "Puerto Rico",
}

# Inverse: "AL" -> "01"
STATE_TO_FIPS = {v: k for k, v in FIPS_TO_STATE.items()}


def fips_to_state_abbr(state_fips: str) -> str:
    return FIPS_TO_STATE.get(state_fips, f"??{state_fips}")


def build_fips(state_code: int, county_code: int) -> str:
    """Build 5-digit FIPS from state and county codes."""
    state_str = str(int(state_code)).zfill(2)
    county_str = str(int(county_code)).zfill(3)
    return state_str + county_str


def download_data():
    """Download county1011.zip."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    if ZIP_PATH.exists():
        print(f"  ZIP already downloaded: {ZIP_PATH}")
        return
    print(f"  Downloading {ZIP_URL} ...")
    import urllib.request
    urllib.request.urlretrieve(ZIP_URL, ZIP_PATH)
    size_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    print(f"  Downloaded: {size_mb:.1f} MB")


def extract_and_parse():
    """Extract all XLS files and parse county-to-county pairs."""
    print("  Extracting and parsing XLS files ...")
    zf = zipfile.ZipFile(ZIP_PATH)
    xls_files = [n for n in zf.namelist() if n.endswith('.xls')]
    print(f"  Found {len(xls_files)} XLS files")

    # Storage: (origin_fips, dest_fips) -> {returns, exemptions, agi}
    inflow_pairs = {}   # dest_county = state being flowed into
    outflow_pairs = {}  # origin_county = state being flowed from

    # County name registry: fips -> {name, state_abbr}
    county_names = {}

    for xls_name in sorted(xls_files):
        # Determine if inflow (co1011iXX) or outflow (co1011oXX)
        basename = os.path.basename(xls_name).replace('.xls', '')
        is_inflow = 'co1011i' in basename.lower() or ('i' in basename[6:7] if len(basename) > 7 else False)
        # More reliably: check filename pattern co1011i{state} vs co1011o{state}
        # co1011ial.xls = inflow to AL, co1011oal.xls = outflow from AL
        parts = basename.replace('co1011', '')
        if parts.startswith('i'):
            is_inflow = True
        elif parts.startswith('o'):
            is_inflow = False
        else:
            continue

        try:
            data = zf.read(xls_name)
            tmp_path = RAW_DIR / xls_name
            tmp_path.write_bytes(data)
            wb = xlrd.open_workbook(str(tmp_path))
            sh = wb.sheet_by_index(0)
            tmp_path.unlink()  # clean up
        except Exception as e:
            print(f"    WARNING: Could not parse {xls_name}: {e}")
            continue

        for r in range(6, sh.nrows):
            col0 = sh.cell_value(r, 0)  # state code (col A)
            col1 = sh.cell_value(r, 1)  # county code (col B)
            col2 = sh.cell_value(r, 2)  # other state code (col C)
            col3 = sh.cell_value(r, 3)  # other county code (col D)
            col4 = sh.cell_value(r, 4)  # other state name (col E)
            col5 = sh.cell_value(r, 5)  # other county name (col F)
            returns_val = sh.cell_value(r, 6)   # number of returns
            exemptions_val = sh.cell_value(r, 7)  # number of exemptions
            agi_val = sh.cell_value(r, 8)         # aggregate AGI (thousands)

            # Skip non-numeric rows
            if not isinstance(col0, float) and not isinstance(col0, int):
                continue

            state1 = int(col0)
            county1 = int(col1) if isinstance(col1, (float, int)) else 0
            state2 = int(col2) if isinstance(col2, (float, int)) else 0
            county2 = int(col3) if isinstance(col3, (float, int)) else 0

            # Skip aggregate/special rows (state 96=US&Foreign, 97=US total, 98=Foreign)
            if state2 >= 90:
                continue
            # Skip rows with county code 0 (state totals, non-migrants label)
            if county2 <= 0:
                continue
            # Skip "Non-Migrants" (same county)
            if state1 == state2 and county1 == county2:
                continue

            # Safe int conversion — some cells have string values like 'd18' (Excel artifacts)
            def safe_int(v):
                if isinstance(v, (int, float)):
                    return int(v)
                if isinstance(v, str):
                    try:
                        return int(float(v))
                    except (ValueError, TypeError):
                        return 0
                return 0

            returns_n = safe_int(returns_val)
            exemptions_n = safe_int(exemptions_val)
            agi_n = safe_int(agi_val)

            if returns_n <= 0:
                continue

            # Build FIPS codes
            fips1 = build_fips(state1, county1)
            fips2 = build_fips(state2, county2)

            # Register county names from the "other" column (col4, col5)
            other_state_abbr = str(col4).strip() if col4 else ""
            other_county_name = str(col5).strip() if col5 else ""
            if fips2 not in county_names and other_state_abbr:
                county_names[fips2] = {
                    "name": other_county_name,
                    "state": other_state_abbr,
                }

            # Also register county1 name from state context if possible
            if fips1 not in county_names:
                state1_abbr = fips_to_state_abbr(str(state1).zfill(2))
                county_names[fips1] = {
                    "name": f"County {county1}",  # placeholder, will be enriched
                    "state": state1_abbr,
                }

            if is_inflow:
                # inflow to state1: people moved FROM fips2 TO fips1
                pair_key = (fips2, fips1)  # origin, destination
                if pair_key not in inflow_pairs:
                    inflow_pairs[pair_key] = {"returns": 0, "exemptions": 0, "agi": 0}
                inflow_pairs[pair_key]["returns"] += returns_n
                inflow_pairs[pair_key]["exemptions"] += exemptions_n
                inflow_pairs[pair_key]["agi"] += agi_n
            else:
                # outflow from state1: people moved FROM fips1 TO fips2
                pair_key = (fips1, fips2)  # origin, destination
                if pair_key not in outflow_pairs:
                    outflow_pairs[pair_key] = {"returns": 0, "exemptions": 0, "agi": 0}
                outflow_pairs[pair_key]["returns"] += returns_n
                outflow_pairs[pair_key]["exemptions"] += exemptions_n
                outflow_pairs[pair_key]["agi"] += agi_n

    print(f"  Parsed {len(inflow_pairs):,} county-to-county inflow pairs")
    print(f"  Parsed {len(outflow_pairs):,} county-to-county outflow pairs")
    print(f"  Registered {len(county_names):,} county names")

    return inflow_pairs, outflow_pairs, county_names


def build_county_aggregates(inflow_pairs, outflow_pairs, county_names):
    """Build per-county migration aggregates."""
    counties = {}

    # From inflow: people moving INTO each county
    for (origin, dest), data in inflow_pairs.items():
        if dest not in counties:
            counties[dest] = {
                "fips": dest,
                "inflow_total": 0,
                "outflow_total": 0,
                "top_origins": [],    # (fips, returns, exemptions, agi)
                "top_destinations": [],
            }
        counties[dest]["inflow_total"] += data["returns"]
        counties[dest]["top_origins"].append(
            (origin, data["returns"], data["exemptions"], data["agi"])
        )

    # From outflow: people moving OUT OF each county
    for (origin, dest), data in outflow_pairs.items():
        if origin not in counties:
            counties[origin] = {
                "fips": origin,
                "inflow_total": 0,
                "outflow_total": 0,
                "top_origins": [],
                "top_destinations": [],
            }
        counties[origin]["outflow_total"] += data["returns"]
        counties[origin]["top_destinations"].append(
            (dest, data["returns"], data["exemptions"], data["agi"])
        )

    # Sort and trim to top 15
    for fips, c in counties.items():
        c["top_origins"].sort(key=lambda x: -x[1])
        c["top_destinations"].sort(key=lambda x: -x[1])
        c["top_origins"] = c["top_origins"][:15]
        c["top_destinations"] = c["top_destinations"][:15]
        c["net_migration"] = c["inflow_total"] - c["outflow_total"]

    # Add county names
    for fips, c in counties.items():
        if fips in county_names:
            c["name"] = county_names[fips]["name"]
            c["state"] = county_names[fips]["state"]
        else:
            c["name"] = f"County {fips}"
            c["state"] = fips_to_state_abbr(fips[:2])

    print(f"  Built {len(counties):,} county aggregates")
    return counties


def load_centroids():
    """Load county centroids from neighborhood-health detail shards."""
    nh_detail_dir = Path(
        "/home/ray/greattomb/0th-floor-exterior/east-mausoleum/"
        "projects/neighborhood-health/site/data/details"
    )
    centroids = {}
    if nh_detail_dir.exists():
        for shard_file in sorted(nh_detail_dir.glob("*.json")):
            try:
                with open(shard_file) as f:
                    shard_data = json.load(f)
                for fid, data in shard_data.items():
                    lat = data.get("lat")
                    lon = data.get("lon")
                    name = data.get("name", "")
                    if lat is not None and lon is not None:
                        centroids[fid] = {"lat": lat, "lon": lon, "county": name}
            except Exception:
                pass

    print(f"  Loaded {len(centroids):,} county centroids from neighborhood-health")
    return centroids


def build_search_index(counties):
    """Build letter-sharded search index."""
    SEARCH_DIR.mkdir(parents=True, exist_ok=True)
    letter_bins = defaultdict(list)

    for fips, c in counties.items():
        county_name = c.get("name", "")
        state_abbr = c.get("state", "")
        state_name = STATE_NAMES.get(state_abbr, state_abbr)
        first_letter = county_name[0].upper() if county_name else "#"
        if not first_letter.isalpha():
            first_letter = "#"

        letter_bins[first_letter].append({
            "fips": fips,
            "county": county_name,
            "state": state_abbr,
            "stateName": state_name,
            "inflow": c["inflow_total"],
            "outflow": c["outflow_total"],
            "net": c["net_migration"],
        })

    for letter, entries in letter_bins.items():
        entries.sort(key=lambda x: x["county"])
        safe_letter = letter.lower().replace("#", "num")
        path = SEARCH_DIR / f"{safe_letter}.json"
        with open(path, "w") as f:
            json.dump(entries, f)

    # Build index of letters
    index = {letter: len(entries) for letter, entries in letter_bins.items()}
    with open(SEARCH_DIR / "_index.json", "w") as f:
        json.dump({"letters": sorted(index.keys()), "counts": index, "total": sum(index.values())}, f)

    print(f"  Built search index: {sum(index.values()):,} counties across {len(index)} letters")


def build_detail_shards(counties):
    """Build MD5-keyed detail shards."""
    DETAIL_DIR.mkdir(parents=True, exist_ok=True)
    shards = defaultdict(dict)

    for fips, c in counties.items():
        md5 = hashlib.md5(fips.encode()).hexdigest()
        shard_key = md5[:2]

        # Enrich top origins/destinations with names
        top_origins = []
        for orig_fips, ret, exm, agi in c["top_origins"]:
            orig = counties.get(orig_fips, {})
            top_origins.append({
                "fips": orig_fips,
                "county": orig.get("name", orig_fips),
                "state": orig.get("state", ""),
                "returns": ret,
                "exemptions": exm,
                "agi": agi,
            })

        top_dest = []
        for dest_fips, ret, exm, agi in c["top_destinations"]:
            dest = counties.get(dest_fips, {})
            top_dest.append({
                "fips": dest_fips,
                "county": dest.get("name", dest_fips),
                "state": dest.get("state", ""),
                "returns": ret,
                "exemptions": exm,
                "agi": agi,
            })

        state_abbr = c.get("state", "")
        state_name = STATE_NAMES.get(state_abbr, state_abbr)

        shards[shard_key][fips] = {
            "fips": fips,
            "county": c.get("name", ""),
            "state": state_abbr,
            "stateName": state_name,
            "inflow": c["inflow_total"],
            "outflow": c["outflow_total"],
            "net": c["net_migration"],
            "topOrigins": top_origins,
            "topDestinations": top_dest,
        }

    for shard_key, data in shards.items():
        path = DETAIL_DIR / f"{shard_key}.json"
        with open(path, "w") as f:
            json.dump(data, f)

    print(f"  Built {len(shards)} detail shards")


def build_state_browse(counties):
    """Build per-state county rankings."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_bins = defaultdict(list)

    for fips, c in counties.items():
        state_abbr = c.get("state", "")
        if not state_abbr:
            continue
        state_bins[state_abbr].append({
            "fips": fips,
            "county": c.get("name", ""),
            "inflow": c["inflow_total"],
            "outflow": c["outflow_total"],
            "net": c["net_migration"],
        })

    for state_abbr, entries in state_bins.items():
        state_name = STATE_NAMES.get(state_abbr, state_abbr)
        entries.sort(key=lambda x: -x["net"])
        total_net = sum(e["net"] for e in entries)
        total_inflow = sum(e["inflow"] for e in entries)
        total_outflow = sum(e["outflow"] for e in entries)

        path = STATE_DIR / f"{state_abbr.lower()}.json"
        with open(path, "w") as f:
            json.dump({
                "state": state_abbr,
                "stateName": state_name,
                "totalNet": total_net,
                "totalInflow": total_inflow,
                "totalOutflow": total_outflow,
                "counties": entries,
            }, f)

    # Build state index
    state_index = {}
    for abbr in sorted(state_bins.keys()):
        state_name = STATE_NAMES.get(abbr, abbr)
        entries = state_bins[abbr]
        state_index[abbr] = {
            "name": state_name,
            "countyCount": len(entries),
            "totalNet": sum(e["net"] for e in entries),
            "totalInflow": sum(e["inflow"] for e in entries),
            "totalOutflow": sum(e["outflow"] for e in entries),
        }

    with open(STATE_DIR / "_index.json", "w") as f:
        json.dump(state_index, f)

    print(f"  Built state browse: {len(state_bins)} states")


def build_proximity(counties, centroids):
    """Build proximity shards for address-based search."""
    PROX_DIR.mkdir(parents=True, exist_ok=True)
    state_bins = defaultdict(list)

    matched = 0
    for fips, c in counties.items():
        if fips in centroids:
            state_abbr = c.get("state", "")
            state_bins[state_abbr].append({
                "fips": fips,
                "county": c.get("name", ""),
                "state": state_abbr,
                "lat": centroids[fips]["lat"],
                "lon": centroids[fips]["lon"],
                "inflow": c["inflow_total"],
                "outflow": c["outflow_total"],
                "net": c["net_migration"],
            })
            matched += 1

    for state_abbr, entries in state_bins.items():
        path = PROX_DIR / f"{state_abbr.lower()}.json"
        with open(path, "w") as f:
            json.dump(entries, f)

    print(f"  Built proximity: {matched:,} counties across {len(state_bins)} states")


def build_meta(counties):
    """Build site metadata."""
    total_inflow = sum(c["inflow_total"] for c in counties.values())
    total_outflow = sum(c["outflow_total"] for c in counties.values())
    county_count = len(counties)

    meta = {
        "data_source": "IRS Statistics of Income (SOI)",
        "data_years": "2010–2011",
        "data_url": "https://www.irs.gov/statistics/soi-tax-stats-migration-data",
        "counties": county_count,
        "totalInflowReturns": total_inflow,
        "totalOutflowReturns": total_outflow,
        "generated": "",
    }
    from datetime import datetime
    meta["generated"] = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

    with open(DATA_DIR / "meta.json", "w") as f:
        json.dump(meta, f)

    print(f"  Meta: {county_count:,} counties, {total_inflow:,} total inflow, {total_outflow:,} total outflow")


def build_site(inflow_pairs, outflow_pairs, county_names, centroids):
    """Full site build."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    counties = build_county_aggregates(inflow_pairs, outflow_pairs, county_names)
    build_search_index(counties)
    build_detail_shards(counties)
    build_state_browse(counties)
    build_proximity(counties, centroids)
    build_meta(counties)

    # Compute site size
    total_size = sum(
        sum(f.stat().st_size for f in d.rglob("*.json") if f.is_file())
        for d in [SEARCH_DIR, DETAIL_DIR, STATE_DIR, PROX_DIR, DATA_DIR]
        if d.exists()
    )
    print(f"\n  Site data size: {total_size / (1024*1024):.1f} MB")
    return counties


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    parser.add_argument("--skip-download", action="store_true")
    args = parser.parse_args()

    if not args.build_only:
        download_data()

    if args.fetch_only:
        print("Done (fetch only).")
        return

    # Load centroids for name enrichment and proximity
    centroids = load_centroids()

    # Parse all XLS files
    inflow_pairs, outflow_pairs, county_names = extract_and_parse()

    # Enrich county names from centroids
    enriched = 0
    for fips, info in county_names.items():
        if info["name"].startswith("County ") and fips in centroids:
            centroid_name = centroids[fips].get("county", "")
            if centroid_name and not centroid_name.startswith("County "):
                info["name"] = centroid_name
                enriched += 1

    # Normalize county name suffixes
    suffixes = [" County", " Parish", " Borough", " Census Area", " City", " Municipio"]
    for fips, info in county_names.items():
        for suffix in suffixes:
            if info["name"].endswith(suffix):
                info["name"] = info["name"][:-len(suffix)]
                break

    print(f"  Enriched {enriched} county names, normalized suffixes")

    # Build site
    build_site(inflow_pairs, outflow_pairs, county_names, centroids)

    print("\nDone.")


if __name__ == "__main__":
    main()
