# Seeed RK Peripherals

> **Maintained by**: Seeed Studio  
> **Repository**: https://github.com/Seeed-Studio/ai-skills  
> **Schema Version**: `2.0.0`  
> **License**: MIT

Hardware bring-up, interface programming, live board probing, and SoC accelerator tuning skill for Seeed Studio Rockchip Armbian boards.

It separates **two layers**:

- **Self-contained runtime package**: End users and AI assistants only need `SKILL.md`, `references/*.md`, `assets/catalog.json`, `assets/wiring/*.svg`, `scripts/cli.py`, and `scripts/probe.py` (Python >= 3.11 standard library only; works without the upstream `references/` checkout).
- **Recipe-driven maintainer pipeline**: Maintainers add or update boards solely through structured inputs under `assets/data/inputs/` (`recipes/`, `schematics/`, `parts/`, `observations/`), closed-world XML/JSON schemas (`assets/schemas/`), deterministic extractors (`scripts/tools/extract_soc.py`, `scripts/tools/extract_board.py`), static compilation (`scripts/tools/compiler.py`), and release verification (`scripts/tools/maintain.py`). Adding a new board or revision requires **zero board-specific Python code**.

## Archived Boards

| SoC | Board ID | Revision | Branches | Connectors | Internal Modules | Live Observation |
| --- | --- | --- | --- | --- | --- | --- |
| `rk3576` | `recomputer-rk3576-devkit` | `v1.0` | `edge, vendor` | 18 | 8 | `present` |
| `rk3588` | `recomputer-rk3588-devkit` | `v1.11` | `edge, vendor` | 23 | 10 | `missing` |

See [`references/SUPPORT.md`](references/SUPPORT.md) for the full auto-generated connector, wiring SVG, and SoC internal module matrix.

---

## Prerequisites & Environment

### Runtime (End Users)

- **Python >= 3.11** standard library only (`python3 -I -S` clean; zero third-party packages).
- No local clone of `references/` is required at runtime.

### Maintenance (Adding or Updating Boards)

- **Python >= 3.11** standard library only for all scripts in `scripts/tools/` and `tests/` (`python3 -I -S` clean).
- **Local upstream source tree** (default: repo-root `references/`), containing:
  - `linux-rockchip/` (Rockchip vendor kernel DTS/DTSI and overlays)
  - `armbian-build/` (Armbian board configs, family configs, boot scripts, edge DTS/overlays)
  - `hardware/` (CAD schematics/netlists and component/SoC datasheet PDFs)
- **Companion Agent Skills** used independently during input authoring (never imported or invoked via `subprocess` by any script in `seeed-rk-peripherals`; install their own dependencies before running them):
  - [`schematic-analyzer`](../schematic-analyzer/README.md): traces KiCad or Cadence OrCAD/Allegro schematics into `assets/data/inputs/schematics/<board>-<revision>.sch.xml`. Requires `pip install -r skills/schematic-analyzer/scripts/requirements.txt` (`pyyaml`, plus `kicad-cli` on `PATH` for KiCad projects).
  - [`ee-datasheet-master`](../ee-datasheet-master/README.md): extracts datasheet electrical limits, pin pairs, and verbatim page citations into `assets/data/inputs/parts/<part-id>.part.xml`. Requires `pip install -r skills/ee-datasheet-master/scripts/requirements.txt` (`pymupdf`, `pdfplumber`, `pypdfium2`).

---

## Quick Start (Runtime Usage)

All runtime queries read the pre-compiled `assets/catalog.json` and emit single-line compact JSON to `stdout`:

```bash
# Discover connectors and internal modules on a board
python3 skills/seeed-rk-peripherals/scripts/cli.py lookup \
  --board recomputer-rk3576-devkit --fields summary

# Query a specific connector or internal module (--fields accepts one enum per call)
python3 skills/seeed-rk-peripherals/scripts/cli.py lookup \
  --board recomputer-rk3576-devkit --revision v1.0 --branch vendor \
  --target j3-40pin --interface spi --fields all

python3 skills/seeed-rk-peripherals/scripts/cli.py lookup \
  --board recomputer-rk3576-devkit --revision v1.0 \
  --target rknpu --target-kind internal_module --fields modules

# Zero-install live board probe over SSH, then reconcile against catalog.json on host
ssh <user>@<board> 'python3 -' < skills/seeed-rk-peripherals/scripts/probe.py > /tmp/probe.json
python3 skills/seeed-rk-peripherals/scripts/cli.py reconcile --probe /tmp/probe.json

# Shorthand when running directly on the target board
python3 skills/seeed-rk-peripherals/scripts/cli.py probe --reconcile
```

Runtime exit codes:
- `0`: `ok`
- `1`: `error` (invalid arguments, missing/corrupt catalog or probe JSON)
- `2`: `blocked` or `host_mismatch` (for example: missing `--board` on a non-`summary` query, multi-revision disambiguation required, or running `probe.py` on a non-Rockchip/non-Seeed host)

---

## Directory Layout & Data Flow

```text
skills/seeed-rk-peripherals/
├── SKILL.md                          # Runtime AI instructions (do not mention scripts/tools/ here)
├── README.md                         # This developer & maintainer guide
├── references/
│   ├── SUPPORT.md                    # Auto-generated board/connector/module matrix (do not edit)
│   └── *.md                          # English runtime topic guides (YAML frontmatter validated)
├── scripts/
│   ├── cli.py                        # Read-only runtime CLI: lookup, reconcile, probe
│   ├── probe.py                      # Standalone zero-install target board probe collector
│   └── tools/                        # Maintainer-only stdlib pipeline (never exposed in SKILL.md)
│       ├── schema.py                 # Closed-world XSD 1.0 & JSON Schema 2020-12 subset validator
│       ├── extract_soc.py            # Deterministic SoC extractor -> generated/socs/*.soc.xml
│       ├── extract_board.py          # Deterministic board extractor -> generated/boards/*/*.board.xml
│       ├── compiler.py               # Pre-joins pins/parts/DAGs/branches -> catalog.json + SVGs + SUPPORT.md
│       └── maintain.py               # Maintainer CLI: build and check gates
├── assets/
│   ├── catalog.json                  # Auto-generated runtime hardware catalog (do not edit)
│   ├── wiring/*.svg                  # Auto-generated pin_header wiring diagrams (do not edit)
│   ├── schemas/                      # Closed Schema 2.0.0 definitions (single source of enums)
│   │   ├── common.xsd
│   │   ├── recipe.xsd
│   │   ├── schematic.xsd
│   │   ├── part-datasheet.xsd
│   │   ├── observation.xsd
│   │   ├── soc.xsd
│   │   ├── board.xsd
│   │   ├── probe-snapshot.schema.json
│   │   └── topic-frontmatter.schema.json
│   └── data/
│       ├── inputs/                   # ONLY hand/skill-authored data directory
│       │   ├── recipes/              # soc-<soc>.recipe.xml and <board>.recipe.xml
│       │   ├── schematics/           # <board>-<revision>.sch.xml (from schematic-analyzer)
│       │   ├── parts/                # <part-id>.part.xml (from ee-datasheet-master)
│       │   └── observations/         # <board>-<revision>.obs.xml (optional live observations)
│       ├── generated/                # Auto-generated intermediate XMLs (do not edit)
│       │   ├── socs/<soc>.soc.xml
│       │   └── boards/<board>/<revision>.board.xml
│       └── samples/*probe*.json      # Sanitized probe JSON snapshots for tests & validation
├── tests/                            # Isolated stdlib unittest suite
└── evals/                            # Offline isolated evaluation cases & fixtures
```

### Data Flow

```text
Upstream sources (references/) + Companion Skills (schematic-analyzer, ee-datasheet-master)
   │
   ▼
assets/data/inputs/
  ├── recipes/soc-<soc>.recipe.xml      ──▶ extract_soc.py   ──▶ assets/data/generated/socs/<soc>.soc.xml
  ├── schematics/<board>-<rev>.sch.xml ─┐
  ├── parts/<part-id>.part.xml         ─┼─▶ extract_board.py ──▶ assets/data/generated/boards/<board>/<rev>.board.xml
  └── recipes/<board>.recipe.xml       ─┘                             │
  └── observations/<board>-<rev>.obs.xml ─────────────────────────────┤
                                                                      ▼
                                                           maintain.py build (compiler.py)
                                                             ├── assets/catalog.json
                                                             ├── assets/wiring/*.svg
                                                             └── references/SUPPORT.md
```

**Golden rule**: Only edit files under `assets/data/inputs/` (plus `assets/data/samples/` when adding sanitized probe fixtures). Never manually edit `assets/data/generated/`, `assets/catalog.json`, `assets/wiring/*.svg`, or `references/SUPPORT.md`.

---

## Adding a New Board (or Board Revision)

### 1. What to Prepare (Upstream Materials Checklist)

Place upstream files under your `--upstream` root (typically `references/` at the repository root, which is excluded from packaged runtime distributions):

| Category | Required? | What to Prepare | Expected Location under `references/` |
| --- | --- | --- | --- |
| **Board Schematic & Netlist** | Required | **Cadence OrCAD/Allegro**: OrCAD Capture XML export (`.xml`) + Allegro netlist (`pstxnet.dat`, `pstxprt.dat`, `pstchip.dat`), **or KiCad**: `.kicad_sch`. Also note the SoC refdes (e.g., `U7`) and connector refdes/pin counts. | `hardware/<board-dir>/...` |
| **Part Datasheets (PDF)** | Conditional (required for any new IC) | Text-based PDFs for every level shifter, I2C buffer, IO expander, PMIC, PD controller, codec, PHY, power switch, or wireless IC on the board that is not already in `assets/data/inputs/parts/`. | `hardware/datasheets/<pdf_file>` |
| **SoC Datasheet (PDF)** | Only for a new SoC | SoC datasheet PDF documenting GPIO bank IO power domains. | `hardware/datasheets/<soc_pdf>` |
| **Kernel Device Tree** | Required | Vendor board `.dts` (+ optional camera `.dtsi`), edge board `.dts`, vendor overlay `*.dts` directory, and optional edge overlay `*.dtso` directory. For a new SoC: vendor base `.dtsi`, pinctrl `.dtsi`, and optional edge base `.dtsi`. | `linux-rockchip/...` and `armbian-build/...` |
| **Armbian Config & Boot Script** | Required | Board `.conf`, family `.conf`, vendor common `.inc`, boot script (`.cmd`), plus exact `vendor` and `edge` kernel series names. | `armbian-build/config/...` |
| **Live Target Board** | Optional initially | A booted Armbian board reachable via SSH/shell to record `obs.xml` and a sanitized `*probe*.json` sample. If unavailable, omit `obs.xml`; `compiler.py` marks live observation as `missing` and surfaces actionable `gaps[]`. | Live board over SSH |

---

### 2. Guided Extraction Playbook (Handling Non-Deterministic Agent Skills)

`schematic-analyzer` and `ee-datasheet-master` are LLM-driven Agent Skills whose raw outputs are free-form JSON/Markdown analyses rather than rigid XML. Without a fixed extraction order and verification pass, non-deterministic output can drop intermediate hops, misclassify ferrite-bead power pins or DNP paths, substitute headline datasheet speeds for actual board operating-point limits, or assign `3300` mV to differential lanes.

Because `seeed-rk-peripherals` keeps zero script-level imports or subprocess calls to external skills, use the workflow below to convert their outputs into deterministic Schema `2.0.0` XML inputs and verify both structural and physical accuracy.

#### Interlocked Extraction Order Across Skills

```text
1. generated/socs/<soc>.soc.xml
   └─ Provides exact power_domain names and valid soc_pad list
       │
       ▼
2. schematic-analyzer (Phases 0–2: Discovery)
   └─ Resolves SoC <io_domains>, inventories connectors, and discovers traversed ICs
      plus their board supply rails (e.g., VCCA = 1.8 V, VCCB = 3.3 V or 5.0 V)
       │
       ▼
3. ee-datasheet-master (Part Extraction)
   └─ Extracts new ICs into inputs/parts/<part-id>.part.xml with <pin_pairs>,
      board-voltage <operating_points>, and verbatim numeric <citations>
       │
       ▼
4. schematic-analyzer (Phases 3–4: Pin Tracing & DTS Cross-Check)
   └─ Traces every pin 1..pin_count hop-by-hop into inputs/schematics/<board>-<revision>.sch.xml,
      then cross-checks against board DTS / cam.dtsi
```

---

#### A. Extracting Schematic Connectivity (`schematic-analyzer` → `inputs/schematics/<board>-<revision>.sch.xml`)

##### Extraction Approach & Core Rules

1. **Query structure first; never dump raw files or guess from labels**:
   - Drive analysis strictly through `skills/schematic-analyzer/scripts/schematic-cli.py` (`overview`, `query --page`, `--component`, `--net`). Never load raw `.kicad_sch`, OrCAD `.xml`, or Allegro `pstxnet.dat` files directly into context.
   - Never infer `soc_pad`, `voltage_mv`, or bus function from connector pin names or net names alone—trace every signal to its physical endpoint.
2. **Keep `NC`, `DNP`, and real passive paths distinct**:
   - **No-Connect (`IsNoConnect`)**: mark `default_state="nc_by_default"` and `endpoint_kind="nc"`, preserving literal schematic pin names (for example `5`, `6`, `NC_1`, `RESERVED_1`).
   - **DNP (`ASSY=DNP` / `POPULATE=NO`)**: do not trace unpopulated alternative paths as default connectivity.
   - **Series passives & power beads**: trace through `0Ω` resistors, series diodes (e.g., `D32` on RTC battery), and ferrite beads (e.g., `FB6`/`FB7` connecting Mini-PCIe pins 24/39/41 to `VDD_LTE_3V3` `3300` mV rather than marking them NC).
3. **Normalize `soc_pad` while preserving literal `endpoint_pin`**:
   - Strip pull-bias or multi-function pin text to the exact `GPIO[0-4]_[A-D][0-7]` pad name from `generated/socs/<soc>.soc.xml` (e.g., `GPIO4_B4_D` → `soc_pad="GPIO4_B4"`), while preserving the full schematic pin label in `endpoint_pin`.
4. **Trace multi-hop `<trace_chain>` in connector-to-endpoint order**:
   - Number `<hop order="1..N">` starting at the connector pin toward the SoC pad, IO expander, or power rail. Record every `series_passive`, `diode`, `isolator`, `bus_buffer`, `level_shifter`, and `io_expander` with `refdes`, `kind`, `part_ref` (mandatory on `level_shifter` and `bus_buffer`), `in_pin`, `out_pin`, `in_net`, `out_net`, `page_index`, and `page_name`.
   - For example, on `recomputer-rk3576-devkit` `j21-mpcie` pin 30 (`MINIPCIE_I2C_SCL`), the trace chain records three ordered hops:
     1. `R405` (`series_passive`, `1 → 2`)
     2. `U37` (`bus_buffer`, `part_ref="tca9801"`, `SCLB → SCLA`)
     3. `U5` (`level_shifter`, `part_ref="txs0108e"`, `B2 → A2`) → `U7` (`GPIO3_C0`)
5. **Enforce strict voltage and isolator rules**:
   - **SoC IO domains**: resolve every bank voltage from the SoC power pins in `<io_domains>` (1.8 V vs 3.3 V vs 1.2 V)—never assume a 3.3 V default.
   - **Translated or buffered pins**: record the connector-side supply `voltage_mv` (e.g., `3300` mV on 40-pin GPIOs via `TXS0108E`, or `5000` mV on fan PWM via `SN74LVC1T45`).
   - **Open-drain MOSFET isolators** (e.g., fan tach `J9.2` via `Q27`/`Q4`): set `isolator_ref`, `isolator_kind="open_drain_nmos"`, and a `kind="isolator"` hop (`D → S`).
   - **Differential / non-GPIO pins (`endpoint_kind="other"`)**: omit `voltage_mv` on MIPI CSI/DSI D-PHY lanes, USB D+/D-, USIM `DATA`/`CLK`/`RST`, etc., unless the voltage is explicitly established by a `level_shifter`, `bus_buffer`, or `diode` hop.

##### Fixed 5-Phase Extraction Order

1. **Phase 0 — Source Hash & Project Overview**:
   - Compute `sha256sum references/<project_path>` and record it in `<source_project source_sha256="..."/>`.
   - Run `python3 skills/schematic-analyzer/scripts/schematic-cli.py overview <project_dir>` to capture the page index, verify `soc_refdes`, list DNP components, and inspect `project_connectivity_warnings`.
2. **Phase 1 — Resolve All SoC `<io_domains>`**:
   - List every `power_domain` present in `assets/data/generated/socs/<soc>.soc.xml`.
   - Query the SoC (`schematic-cli.py query <project_dir> --component <soc_refdes> --full`), trace each IO power pin (including series resistors like `R68`, `R431`, `R441`) to its supply rail, and verify the rail voltage in `mV` on the PMIC/regulator schematic page.
3. **Phase 2 — Connector & Intermediate IC Inventory (Part Checkpoint)**:
   - Query each connector marked `extract_pins="true"` (`query <project_dir> --component <J_refdes> --full`) to capture `page_index`, `page_name`, `pin_count`, and raw pin names/nets.
   - Identify every traversed active IC (level shifters, I2C buffers, IO expanders, MOSFET isolators) and query each IC's `VCCA`/`VCCB`/`VCC` supply nets.
   - **Checkpoint**: before writing `.sch.xml`, run **Playbook B (`ee-datasheet-master`)** for every active IC not already in `assets/data/inputs/parts/`.
4. **Phase 3 — Pin-by-Pin Hop Tracing (`1..pin_count`)**:
   - For each connector pin, follow `query --net <net>` and `query --component <ref>` hop-by-hop from the connector to the SoC pad, IO expander line, power rail, or `other`/`nc` endpoint (ignoring shunt decoupling caps, ESD diodes, and pull-up/down resistors off the main path).
   - Emit `<pin>` and `<trace_chain>` entries in `<board>-<revision>.sch.xml`.
5. **Phase 4 — Cross-Check Against Board DTS**:
   - Compare extracted I2C buses, CSI/DSI `pwdn`/`reset` lines, IO expander lines, fan PWM/TACH pins, and debug UART pins against the vendor/edge board `.dts` and `cam.dtsi`.
   - `compiler.py` populates `conflicts[]` for voltage/MMIO disagreements (observation MMIO vs SoC DTSI, board vs schematic pin `voltage_mv`, unshifted pad voltage vs `<io_domains>`, and pin voltage exceeding a part's `vccb_max_mv`) and `dt_discrepancies[]` for `disabled_by_default` internal modules—it does **not** automatically diff schematic pin routing against DTS bus/GPIO assignments. Resolve any recipe discrepancies before running `extract_board.py`, while keeping `.sch.xml` faithful to the physical schematic (DTS node `default_status` is extracted separately from DTS).

##### Verification & Cross-Check Checklist (`.sch.xml`)

- **Automated checks (`schema.py --validate-xml` + `schema.py --check-all` + `--check-upstream`)**:
  - [ ] Filename matches `<board_id>-<revision>.sch.xml`; `<source_project>` sets `extracted_by="schematic-analyzer"` and matching `source_sha256`.
  - [ ] Every `power_domain` in `generated/socs/<soc>.soc.xml` appears once in `<io_domains>` with a resolved integer `voltage_mv`.
  - [ ] Every `extract_pins="true"` connector in `recipe.xml` is present with matching `refdes`, contiguous pins `1..pin_count`, valid `soc_pad` or `expander_ref`+`expander_line`, matching `<pin_pairs>` on `level_shifter`/`bus_buffer` hops, and omitted `voltage_mv` on non-translated `endpoint_kind="other"` pins.
- **Semantic audit (mandatory before accepting LLM output)**:
  - [ ] Confirm every 1.8 V vs 3.3 V `<io_domains>` entry against the PMIC/regulator schematic page (zero assumed 3.3 V defaults).
  - [ ] Spot-check multi-hop chains (`TXS0108E`, `TCA9801`, `SN74LVC1T45`, `PCA9535`, `Q27`/`Q4`) for correct connector-to-SoC `in_pin`/`out_pin` direction, `refdes`, `part_ref`, and `page_index`/`page_name`.
  - [ ] Confirm DNP branches were not traced as default connections and ferrite-bead/diode power pins were not dropped as `nc_by_default`.
  - [ ] After running `extract_board.py`, inspect auto-derived `<conflict_groups>` to confirm shared pads (e.g., 40-pin header vs Mini-PCIe) match the physical schematic.

---

#### B. Extracting Part Datasheets (`ee-datasheet-master` → `inputs/parts/<part-id>.part.xml`)

##### Extraction Approach & Core Rules

1. **PDF-only grounding (zero prior knowledge)**:
   - Extract every parameter solely from `references/hardware/datasheets/<pdf_file>` using `skills/ee-datasheet-master/scripts/pdf_tools.py`. If a spec is absent from the PDF, omit the optional XML attribute rather than guessing.
2. **Board operating point over headline marketing numbers**:
   - Set `operating_vcca_mv` and `operating_vccb_mv` to the board's actual schematic supply nets, and add `<operating_points>` whenever data rate depends on rail voltages. `compiler.py` overrides top-level speed limits from `<operating_points>` only for dual-supply parts (`operating_vcca_mv` + `operating_vccb_mv`) when `(vcca_mv, vccb_mv)` matches in **exact order** (never swapped).
   - For example, `TXS0108E` advertises `110 Mbps` push-pull / `1.2 Mbps` open-drain on page 1 (at 3.3 V–5 V), whereas its timing table (page 8) limits `1.8 V ↔ 3.3 V` operation to `70000` kbps push-pull and `800` kbps open-drain; `compiler.py` projects the matching `<operating_point>` onto connector pins.
3. **Exact integer schema units**:
   - Convert all values to integer `mV`, `kbps`, `kHz`, and `mA` so decimals are never truncated (for example, `1.2 Mbps` → `max_open_drain_kbps="1200"`, `1.65 V` → `1650`, `400 kHz` → `400`).
4. **Verbatim numeric citations**:
   - Every electrical limit attribute must have a `<citation attribute="..." pdf_file="..." page="N"><quote>...</quote></citation>` with a 1-based page number and verbatim PDF text containing the actual numeric value—never cite bare section headings or chip names alone.
5. **Exact `<pin_pairs>` for pass-through ICs**:
   - Every `level_shifter` or `i2c_buffer` must declare `<pin_pairs>` (`side_a`, `side_b`, `direction`, `vcc_a_pin`, `vcc_b_pin`) using exact datasheet pin names (`A1`–`A8`/`B1`–`B8`, `A`/`B`, `SDAA`/`SDAB`, `SCLA`/`SCLB`) that match the `in_pin`/`out_pin` attributes in `.sch.xml`.

##### Fixed 4-Phase Extraction Order

1. **Phase 1 — PDF Diagnosis & Identity**:
   - Run `python3 skills/ee-datasheet-master/scripts/pdf_tools.py info <pdf_path>` (check `is_text_based` and `cid_ratio`) and `text <pdf_path> 1` to verify the exact `part_number` (matching BOM/schematic MPN) and document `title`. For image-based PDFs, use `render_page` and verify manufacturer + part number visually.
2. **Phase 2 — Locate Limits at the Board's Operating Voltages**:
   - Use `search_table` and `search` (`"Recommended Operating Conditions"`, `"Electrical Characteristics"`, `"Timing Requirements"`, `"Data Rate"`, `"I2C"`, `"IOL"`), then inspect the exact pages with `text` and `tables` (or `render_page` for complex merged tables). Read the column matching the board's `(VCCA, VCCB)` or `VCC`.
3. **Phase 3 — Pinout & Pin-Pair Mapping (Pass-Through ICs)**:
   - Locate `"Pin Configuration"` / `"Pin Functions"` to extract exact `side_a`/`side_b` pin names, power pins, and translation direction (`auto_bidir`, `bidir`, `a_to_b`, `b_to_a`, `open_drain`, `unidir`).
4. **Phase 4 — Unit Conversion, Citations & XML Assembly**:
   - Convert values to integer schema units, populate `<operating_points>` and verbatim numeric `<citations>`, write `assets/data/inputs/parts/<part-id>.part.xml`, and validate against `part-datasheet.xsd`.

##### Verification & Cross-Check Checklist (`.part.xml`)

- [ ] `pdf_file` in `<datasheet>` and every `<citation>` matches the exact filename under `references/hardware/datasheets/`.
- [ ] Every electrical attribute has a `<citation>` with a 1-based `page` and a verbatim `<quote>` containing the actual numeric specification (no heading-only quotes).
- [ ] All units match schema attributes (`_mv`, `_kbps`, `_khz`, `_ma`) without decimal truncation (`1.2 Mbps` = `1200` kbps) or Mbps/kbps confusion.
- [ ] `operating_vcca_mv` / `operating_vccb_mv` match the board's schematic supply rails, and `<operating_points>` includes that `(vcca_mv, vccb_mv)` pair in the exact same A/B order when rate varies by voltage.
- [ ] For `level_shifter` and `i2c_buffer`, `<pin_pairs>` covers every `(in_pin, out_pin)` pair traversed in `.sch.xml` with accurate `direction`.
- [ ] Passes `schema.py --validate-xml assets/schemas/part-datasheet.xsd <file>` and `schema.py --check-upstream references`.

---

### 3. Step-by-Step Build Procedure

#### Step 1 (New SoC Only): Author SoC Recipe & Extract `<soc>.soc.xml`

If the board uses `rk3576` or `rk3588`, skip this step and reuse the existing `soc-*.recipe.xml` and `generated/socs/*.soc.xml`.

For a new SoC:
1. Create `assets/data/inputs/recipes/soc-<soc>.recipe.xml` conforming to `assets/schemas/recipe.xsd` (`<soc_recipe>`). Use [`soc-rk3576.recipe.xml`](assets/data/inputs/recipes/soc-rk3576.recipe.xml) and [`soc-rk3588.recipe.xml`](assets/data/inputs/recipes/soc-rk3588.recipe.xml) as templates:
   - `<sources>`: `vendor_base_dtsi`, `pinctrl_dtsi`, optional `edge_base_dtsi`, and `datasheet`. Only reference SoC `.dtsi` files in `<edge_base_dtsi>` (never a board `.dts`)—`extract_soc.py` rejects non-`.dtsi` paths, and `extract_board.py` adds all SoC `.dtsi` basenames to its include stop list when loading board DTS files.
   - `<power_domains>`: map GPIO pad ranges (e.g., `GPIO0_A0-GPIO0_B3`) to SoC IO domain names.
   - `<pinctrl_rules>`: `<skip_group>` for non-header groups (DDR, eMMC, JTAG, etc.), `<mux_group pattern="..." interface="..."/>` regex rules, and `<ignored_dtsi_node>` for SoC nodes intentionally left unregistered. `extract_soc.py` hard-fails on any unregistered peripheral controller node or unclassified pinctrl mux group.
   - `<controllers>`, `<internal_modules>`, `<pipelines>`, plus `opp_hw_mask` and `internal_watchdog`.
2. Run the SoC extractor:

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/extract_soc.py \
  --recipe skills/seeed-rk-peripherals/assets/data/inputs/recipes/soc-<soc>.recipe.xml \
  --upstream references
```

This validates and writes `assets/data/generated/socs/<soc>.soc.xml`.

#### Step 2: Schematic Discovery & New Part Datasheets (`inputs/parts/*.part.xml`)

1. Start with **Playbook A (Phases 0–2)** above to resolve `<io_domains>`, inventory connectors, and identify every traversed active IC along with its `VCCA`/`VCCB`/`VCC` rails.
2. Check `assets/data/inputs/parts/` first (currently includes `aw35615qnr`, `es8311`, `fcs960kaamd`, `gl852g`, `pca9535`, `pcf8563t`, `rtl8211f-cg`, `sn74lvc1t45`, `sy6280aac`, `tca9801`, `txs0108e`).
3. For each new IC referenced by a connector `<trace_chain>` or `<bridge_bind>`:
   1. Place its datasheet PDF under `references/hardware/datasheets/<pdf_file>`.
   2. Follow **Playbook B (`ee-datasheet-master`)** above to extract electrical limits, board-voltage `<operating_points>`, `<pin_pairs>`, and verbatim numeric `<citations>`.
   3. Save as `assets/data/inputs/parts/<part-id>.part.xml` (kebab-case `id`, `schema_version="2.0.0"`, `part_kind` from `PartKindType`). See [`txs0108e.part.xml`](assets/data/inputs/parts/txs0108e.part.xml) as an example.
   4. Validate against `part-datasheet.xsd`:

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/schema.py \
  --validate-xml skills/seeed-rk-peripherals/assets/schemas/part-datasheet.xsd \
  skills/seeed-rk-peripherals/assets/data/inputs/parts/<part-id>.part.xml
```

#### Step 3: Complete Schematic Pin Tracing (`inputs/schematics/<board>-<revision>.sch.xml`)

1. Complete **Playbook A (Phases 3–4)** above against the upstream schematic and netlist (never parse raw netlists from `seeed-rk-peripherals` scripts).
2. Save the output to `assets/data/inputs/schematics/<board>-<revision>.sch.xml` (filename must match `<board_id>-<revision>.sch.xml`; see [`recomputer-rk3576-devkit-v1.0.sch.xml`](assets/data/inputs/schematics/recomputer-rk3576-devkit-v1.0.sch.xml) and `assets/schemas/schematic.xsd`) and complete the Playbook A semantic checklist.
3. Validate against `schematic.xsd`:

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/schema.py \
  --validate-xml skills/seeed-rk-peripherals/assets/schemas/schematic.xsd \
  skills/seeed-rk-peripherals/assets/data/inputs/schematics/<board>-<revision>.sch.xml
```

#### Step 4: Author the Board Recipe (`inputs/recipes/<board>.recipe.xml`)

Create `assets/data/inputs/recipes/<board>.recipe.xml` conforming to `assets/schemas/recipe.xsd` (`<board_recipe>`). Use [`recomputer-rk3576-devkit.recipe.xml`](assets/data/inputs/recipes/recomputer-rk3576-devkit.recipe.xml) and [`recomputer-rk3588-devkit.recipe.xml`](assets/data/inputs/recipes/recomputer-rk3588-devkit.recipe.xml) as references.

> **Multiple revisions of the same board**: Keep `id` identical and set the new `revision` in a separate recipe file (e.g., `<board>-<rev>.recipe.xml`, never starting with `soc-`), paired with `schematics/<board>-<rev>.sch.xml`. `extract_board.py` writes each revision to `generated/boards/<id>/<revision>.board.xml`.

Check valid closed enum values at any time with:

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/schema.py --dump-enums
```

Key `<board_recipe>` sections to fill accurately:
- **Root attributes & `<aliases>`**: `id` (kebab-case), `revision`, `commercial_name`, `vendor`, `soc_ref`, `soc_refdes`, plus board/DT model aliases for `reconcile` matching.
- **`<schematic_input path="schematics/<board>-<revision>.sch.xml"/>`**.
- **`<upstream_sources>`**:
  - `<dts>`: `vendor_dts`, optional `cam_dtsi_path`, `edge_dts`, `vendor_overlay_glob`, optional `edge_overlay_glob` (paths relative to `--upstream`; both `vendor_dts` and `edge_dts` are required and must exist).
  - `<armbian>`: `board_conf`, `family_conf`, `common_inc`, `boot_script`, `vendor_kernel_series`, `edge_kernel_series` (all four file paths are required by `recipe.xsd` and must exist).
- **`<connectors>`**: declare connectors across the four allowed classes (`pin_header`, `fpc_ribbon`, `expansion_slot`, `standard_port`). Set `extract_pins="true"` (which requires both `refdes` and `pin_count`) on pin headers, FPC ribbons, and slots whose pinout is documented in `.sch.xml`; `extract_board.py` automatically derives additional header interfaces only for `pin_header` and `expansion_slot` (`fpc_ribbon` and `standard_port` must declare all their `<interfaces>` explicitly), derives structural `conflict_groups` and `part_limits`, and `compiler.py` renders an SVG for every `pin_header`.
- **`<internal_module_bindings>`**: bind SoC internal modules (`gpu`, `rknpu`, `vop`, codecs, RGA) to their `vendor_dt_label` and `edge_dt_label`.
- **`<occupied_specs>`**: onboard ICs occupying SoC buses (PMIC, IO expanders with `init_role="io_expander"`, EEPROM, RTC, PD controller, audio codec, Wi-Fi module).
- **`<control_specs>`**, **`<slot_allocation_specs>`**, **`<rail_specs>`**, **`<clock_specs>`**, **`<bridge_specs>`**:
  - Every `vendor_dt_label` / `edge_dt_label` specified in `<rail_specs>` must resolve in the corresponding DTS and carry `regulator-min-microvolt`/`regulator-max-microvolt` (otherwise `compiler.py` fails on missing integer `_mv` voltage).
  - Every `<clock_bind>` must either declare `freq_hz` in the recipe or resolve to a DTS node with a clock frequency property (`clock-frequency`, `system-clock-frequency`, or `assigned-clock-rates`).
  - Prerequisite chains (`power_rail_ref`, `depends_on_refs`) must form an acyclic DAG (cycles fail compilation).
  - Use `hardware_condition` on `<bridge_bind>` for DIP-switch or strap preconditions.
- **`<physical_traits>`**: `<eeprom_selector>`, `<hw_id>`, `<spi_nor>`, `<storage_controllers>` (including `emmc` or `sdhci` when `&sdhci` is enabled causes `vendor` `boot_order` to prepend `emmc`), `<watchdog>`, and `<recovery_controls>`.

Keep all recipe fields strictly objective—never add subjective preference flags, severity labels, or free-form notes.

#### Step 5: Extract `<revision>.board.xml`

Run the deterministic board extractor:

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/extract_board.py \
  --recipe skills/seeed-rk-peripherals/assets/data/inputs/recipes/<board>.recipe.xml \
  --upstream references
```

This validates all cross-references, resolves DTS/Armbian configs and overlays, and writes `assets/data/generated/boards/<board>/<revision>.board.xml`.

#### Step 6 (Optional): Add Live Board Observation & Probe Sample

If you have physical hardware running Armbian:
1. Capture a baseline runtime snapshot over SSH:

```bash
ssh <user>@<board> 'python3 -' < skills/seeed-rk-peripherals/scripts/probe.py > /tmp/<board>-<rev>-<branch>-probe.json
```

2. Sanitize any sensitive identifiers (replace `UUID`s in `IMAGE_UUID`, `cmdline`, `root_source`, `mounts` with `<REDACTED-UUID>`) and save a test fixture under `assets/data/samples/<board>-<rev>-<branch>-probe.json` (must match `*probe*.json` and pass `probe-snapshot.schema.json`).
3. Author observation XML under `assets/data/inputs/observations/` conforming to `assets/schemas/observation.xsd` (recording observed `controller_bindings`, `expander_bindings`, optional `eeprom_sample`, and `observed_at` timestamp; see [`recomputer-rk3576-devkit-v1.0.obs.xml`](assets/data/inputs/observations/recomputer-rk3576-devkit-v1.0.obs.xml)). `compiler.py` loads all `*.obs.xml` files keyed by `(board_ref, revision, branch)`: providing only `vendor` leaves `gap-observation-edge` in `gaps[]`; when observing both branches on the same revision, use two files (for example `<board>-<revision>-vendor.obs.xml` and `<board>-<revision>-edge.obs.xml`) with distinct `id` attributes.

#### Step 7: Build Compiled Artifacts (`catalog.json`, `wiring/*.svg`, `SUPPORT.md`)

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/maintain.py build --skills-dir skills
```

`maintain.py build` validates all schemas and cross-file references, compiles `assets/catalog.json`, verifies full query-space byte budgets, removes any orphan `assets/wiring/*.svg` files, and atomically writes `assets/catalog.json`, `assets/wiring/*.svg`, and `references/SUPPORT.md`.

---

## How to Check & Verify

Run all five checks below before opening a PR or releasing a new board:

### 1. Schema & Upstream Source Integrity

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/schema.py --check-all
python3 skills/seeed-rk-peripherals/scripts/tools/schema.py --check-upstream references
```

- Verifies all 9 closed schemas, every XML under `inputs/` and `generated/`, all `samples/*probe*.json` files, all cross-file ID/pad/expander/pin-pair invariants, and existence + `source_sha256` parity of upstream schematics and datasheet PDFs.

### 2. Full Maintainer Gate & Determinism Parity

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/maintain.py check \
  --skills-dir skills --upstream references
```

- Expected output: `"status": "ok"`, `"warnings": 0`, exit code `0`.
- Enforces:
  - Directory allowlist under `assets/data/` (no stray directories or legacy files).
  - `SKILL.md` line limits and absence of forbidden maintainer-script references.
  - `references/*.md` flat single-level English layout, byte limit (`<= 30720` B), valid YAML frontmatter, and local heading anchors.
  - Byte-identical freshness of `assets/catalog.json`, `assets/wiring/*.svg` (zero missing/orphan files), and `references/SUPPORT.md`.
  - Full query-space byte budget simulation across every board, revision, branch, target, interface, and field (`<= 15360` B targeted, `<= 40960` B broad, zero `_budget_notice`).
  - Deterministic re-extraction SHA-256 parity against `references/` for all SoC and board recipes.

### 3. Seeded Fact Provenance Audit

Sample 50 deterministic lookup facts (pins, internal modules, and power rails) for the new board and verify every fact carries locatable `sources[]` matching the original schematic pages, DTS nodes, and datasheet quotes:

```bash
python3 skills/seeed-rk-peripherals/scripts/tools/maintain.py check \
  --skills-dir skills --sample-facts 50 --board <board> --seed 42
```

### 4. Runtime Lookup, Visual Wiring & Live Board Reconcile

1. Smoke-test `scripts/cli.py lookup` across `summary`, `pins`, `dt`, `power`, `modules`, and `system-traits` for both `vendor` and `edge`; inspect `gaps[]`, `conflicts[]`, `dt_discrepancies`, and `_compacted_fields`.
2. Visually inspect the generated `assets/wiring/<board>-<rev>-*.svg` diagrams and `references/SUPPORT.md`.
3. On a live target board, verify end-to-end probing and reconciliation:

```bash
ssh <user>@<board> 'python3 -' < skills/seeed-rk-peripherals/scripts/probe.py > /tmp/probe.json
python3 skills/seeed-rk-peripherals/scripts/cli.py reconcile --probe /tmp/probe.json
```

Check `matched_boards`, `detected_branch`, `overlay_readiness`, `controller_bindings`, `internal_module_runtime`, and `mismatches[]`.

### 5. Isolated Standard-Library Unit Tests

Run the full test suite in isolated mode (`-I -S` disables user site-packages and site imports, proving pure stdlib execution):

```bash
python3 -I -S -m unittest discover -s skills/seeed-rk-peripherals/tests -v
```

---

## Other Maintainer Guidelines

### Updating an Existing Board & Handling Upstream Drift

- **DTS, overlays, or Armbian config changed**: update `references/`, re-run `extract_soc.py` (if SoC DTSI changed) and `extract_board.py`, then run `maintain.py build` and `maintain.py check --upstream references`. Unrelated boards remain byte-identical.
- **Schematic updated (`source_sha256` drift)**: `maintain.py check --upstream references` flags the SHA-256 mismatch. Re-run `schematic-analyzer` to refresh `inputs/schematics/<board>-<revision>.sch.xml` (updating `source_sha256`), re-run `extract_board.py`, and rebuild.
- **Part datasheet updated**: refresh `inputs/parts/<part-id>.part.xml` via `ee-datasheet-master`, re-run `extract_board.py`, and rebuild.

### Maintaining `SKILL.md` and `references/*.md`

- Keep `references/*.md` flat (single-level under `references/`), English-only (never create `*.zh-CN.md`), at most `30720` bytes per topic file, with valid `topic-frontmatter.schema.json` YAML frontmatter and valid `#anchor` links.
- Keep `SKILL.md` concise (target `<= 250` lines, hard limit `<= 500` lines). Never mention maintainer tools (`scripts/tools/`, `maintain.py`, `extract_soc.py`, `extract_board.py`) or deprecated `armbian-skills/` paths in `SKILL.md`.
- Never manually edit `references/SUPPORT.md`; it is regenerated by `maintain.py build`.

### Common Errors & Troubleshooting

| Symptom / Error | Cause | Fix |
| --- | --- | --- |
| `disallowed entry in assets/data/...` | Extra file or directory inside `assets/data/` | Keep only `inputs/{recipes,schematics,parts,observations}/`, `generated/{socs,boards}/`, and `samples/*probe*.json`. |
| `undeclared attribute` / `unexpected child element` | XML breaks closed-world XSD rules | Check the exact attribute/element order in `assets/schemas/*.xsd` and valid enum values via `schema.py --dump-enums`. |
| `missing SoC power_domain(s) in <io_domains>` | `.sch.xml` omits one or more SoC IO domains | Ensure `<io_domains>` resolves every `power_domain` listed in `generated/socs/<soc>.soc.xml`. |
| `hop (...) does not match declared <pin_pairs>` | Level shifter / bus buffer `in_pin`/`out_pin` mismatch | Verify `in_pin`/`out_pin` against `<pin_pairs>` in `inputs/parts/<part-id>.part.xml`. |
| `endpoint_kind='other' must omit @voltage_mv` | Differential/other pin carries `voltage_mv` without a translating hop | Remove `voltage_mv` on `endpoint_kind="other"` unless translated by `level_shifter`, `bus_buffer`, or `diode`. |
| `Cycle detected in board resource dependency DAG` | Circular `power_rail_ref` / `depends_on_refs` | Break the cycle in `inputs/recipes/<board>.recipe.xml` and re-run `extract_board.py`. |
| `rail '...' missing integer _mv voltage` | DTS regulator lacks `regulator-min-microvolt`/`regulator-max-microvolt` | Verify the `vendor_dt_label` / `edge_dt_label` regulator node in DTS defines microvolt bounds (or check multi-label node declarations). |
| `clock '...' missing freq_hz` | Neither recipe nor DTS specifies clock frequency | Set `freq_hz` on `<clock_bind>` in `recipe.xml` or verify `clock-frequency` / `system-clock-frequency` / `assigned-clock-rates` in DTS. |
| `query-space ... emitted _budget_notice` or `> cap` | Compiled catalog payload exceeds `15360` B / `40960` B | Trim redundant aliases/metadata or verify connector `class` and pin counts; re-run `maintain.py build`. |
| `upstream parity mismatch` or `differs from deterministic rebuild` | `inputs/` changed without regenerating `generated/` or `catalog.json` | Re-run `extract_soc.py` / `extract_board.py` and `maintain.py build`. |
| `HOST_MISMATCH` from `probe.py` / `reconcile` | `probe.py` ran on a non-Rockchip/non-Seeed host (e.g., x86 PC) | Pipe `scripts/probe.py` over SSH into the target Rockchip board (`ssh <user>@<board> 'python3 -' < scripts/probe.py`). |

### Tests, Evals & Repository Hygiene

- **Tests & Evals**: Existing unit tests in `tests/` are data-driven (adding a board will not break hardcoded board counts). Any evaluation cases or fixtures under `evals/` must stay strictly inside `skills/seeed-rk-peripherals/` without referencing repo-root `references/` or `armbian-skills/` (enforced by `maintain.py check`).
- **Packaging**: Keep raw upstream schematics, netlists, datasheet PDFs, and kernel trees in repo-root `references/`—never copy them into `skills/seeed-rk-peripherals/`.
- **Commits**: Keep `AGENTS.md` and workflow/harness edits in separate commits from `skills/seeed-rk-peripherals/` release changes.
- **Release Gate**: Always run both `maintain.py check --skills-dir skills --upstream references` and `python3 -I -S -m unittest discover -s skills/seeed-rk-peripherals/tests -v` before finalizing changes.
