# XML Resume Storage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Store, edit and validate resumes as XML against one XSD, with semantic section types, path-based edit tools with compact results, version meta, and a template-neutral renderer; migrate existing YAML versions.

**Architecture:** `resume/document.py` parses, validates and serialises the XML; `resume/model.py` turns it into a template-neutral data model that the awesome-cv renderer, the Markdown preview and vector search read. `resume/editing.py` applies path operations to the XML tree and reports changes by diffing the tree before and after. `legacy_import.py` converts old YAML dicts and is used by the migration script and the LaTeX importer.

**Tech Stack:** Python 3.12, lxml (XSD 1.0 validation, safe parsing), Jinja2 LaTeX templates, FastMCP 3.1, chromadb.

**Spec:** `docs/superpowers/specs/2026-12-05-xml-edit-view-design.md`

## Global Constraints

- New dependency `lxml>=6,<7`. Parser: `resolve_entities=False`, `no_network=True`, `load_dtd=False`, `huge_tree=False`; reject any DOCTYPE or entity reference; reject input over 1 MB (1_048_576 bytes) before parsing.
- Storage: one `<version_name>.xml` per version in the resume filesystem; validated on every load and save; written canonically (UTF-8, `<?xml version="1.0" encoding="UTF-8"?>`, two-space indent, LF). Version names unchanged; a name ending in `.xml` (or `.yaml`) is refused.
- Section id pattern `^[a-z][a-z0-9_]*$`; reserved `meta`, `header`, `layout`. Semantic types (`summary`, `experience`, `volunteering`, `projects`, `education`, `skills`, `certifications`, `awards`, `publications`, `languages`, `interests`) appear at most once with `id` equal to the element name; `list` and `entries` may repeat.
- Record ids (`entry`, `cert`, `award`, `publication`): 2 characters, first `[a-z]`, second `[a-z0-9]`, unique within the section (936 values).
- Dates: `YYYY`, `YYYY-MM`, `YYYY-MM-DD`; `end` may be `present`.
- `status` ∈ `draft, applied, interviewing, offer, rejected, withdrawn`; `fluency` ∈ `native, fluent, professional, conversational, basic`.
- Inline elements `b`, `i`, `code`, `a href` only in `bullet`, skill `item`, and `position`, `company`, `organization`, `name`, `degree`, `institution`, `title` inside records; no `a` inside `a`.
- Revision = first 12 hex digits of SHA-256 of the stored file bytes.
- Bullet length warning above 220 characters.
- Tool surface is exactly 17 tools (list in Task 8).
- `export_resume(format="xml")` uploads the stored document without `meta`.
- Old YAML files are never deleted: migration moves them to `archive/yaml-<YYYY-MM-DD>/`.
- Repo rules (AGENTS.md): MCP tools ≤ 4 statements, failures raise, dependency direction per `tests/test_structure.py`, docs match reality, `./run_tests.sh` green after every task, `uv run ruff check . && uv run ruff format --check .` clean.

## Review Focus

1. LaTeX special characters and CJK in every printed field, including URLs in `a href` and `profile url` (`%`, `#`, `&`, `_`, `~`, `\`): output must compile and show the literal characters. Test: Task 4 `test_special_characters_render_literally`.
2. Two edits racing on one version: the second must not silently overwrite the first. Test: Task 7 `test_stale_revision_is_refused` plus a per-version lock in editing.
3. Live YAML oddities during migration: `None` values, numbers (e.g. an int zip code), empty `entries: []`, sections without `id`, duplicate ids, legacy `entries` type. Expected: converted or listed as a problem, never a crash or silent drop. Test: Task 3 `test_messy_legacy_values`.
4. Edits that leave the document invalid (delete `header/first_name`, delete the last `bullet` of `summary`, a record id taken by another record): refused with the validation message and line, nothing saved. Test: Task 7 `test_invalid_results_are_not_saved`.
5. Deeply nested or very long inline markup and the 1 MB limit: clear errors, no recursion crash. Test: Task 1 `test_oversized_and_deep_input`.

## Rulings in this plan (deviations from the spec, for the owner)

- The migration verifies content at the data level (every text value of the YAML must appear in the new document; every period must parse) instead of diffing LaTeX from the old and new renderers, which would require keeping the old renderer and templates alive. Visual parity is checked at rollout by comparing old and new PDFs of each live version side by side.
- Meta timestamps, fresh meta on create/copy, `list_resume_versions` with meta and vector search are done in the storage switch (Task 5), not a third commit, because those modules are rewritten there anyway. Delivery is still two parts: storage switch (Tasks 1–6) and path editing (Tasks 7–8). Nothing ships until both are done and migration has run.

---

### Task 1: XSD, example document and `resume/document.py`

**Files:**
- Create: `schemas/resume.xsd`, `schemas/example_resume.xml`, `src/resume_platform/resume/document.py`, `tests/test_document.py`
- Modify: `pyproject.toml`, `uv.lock` (`uv add "lxml>=6,<7"`), `src/resume_platform/paths.py` (`RESUME_XSD_PATH`, `EXAMPLE_RESUME_PATH`)

**Interfaces:**
- Produces:
  - `class DocumentError(ValueError)` with `.line: int | None`; `str()` is `"line N: message"` when a line is known.
  - `parse(text: str | bytes) -> etree._Element` — safe parse + collapse whitespace in single-line values + validate.
  - `parse_fragment(text: str) -> list[etree._Element]` — one or more elements, safe parse, no validation.
  - `validate(root) -> None` — XSD plus checks XSD 1.0 cannot express (below).
  - `serialize(element, *, declaration: bool = False) -> str` — canonical form.
  - `MULTILINE_TAGS = {"notes", "jd", "description", "summary"}`; `INLINE_TAGS = {"b", "i", "code", "a"}`.

- [ ] **Step 1: Write failing tests in `tests/test_document.py`**
  - `test_example_validates`: `parse(EXAMPLE_RESUME_PATH.read_bytes())` succeeds and `serialize(parse(serialize(root)))` equals `serialize(root)`.
  - `test_errors_carry_line_numbers`: an unknown element `<bulet>` on line 7 raises `DocumentError` with `.line == 7` and the element name in the message.
  - `test_rejects_doctype_entities_comments_and_stray_text`: each of `<!DOCTYPE resume [...]>`, `&ent;`, `<!-- x -->` inside a section, and bare text directly under `<experience>` raises `DocumentError`.
  - `test_oversized_and_deep_input`: 1_048_577 bytes raises `DocumentError` mentioning `1 MB` before parsing; a bullet with 200 nested `<b>` either validates or raises `DocumentError` (never `RecursionError`).
  - `test_ids_and_order_are_checked`: duplicate section id, duplicate record id within a section, a `ref` to a missing section, a repeated `ref`, a section missing from `order`, a reserved section id (`meta`), a semantic section whose id differs from its element name, a second `<skills>`, an invalid record id `"1a"` — each raises `DocumentError`. Two `<list>` sections with different ids validate.
  - `test_inline_only_where_allowed`: `<b>` inside `bullet` validates; inside `location` or `period`-like plain fields (`<city>`, `<start>`) raises; `<a href="x"><a href="y">..</a></a>` raises.
  - `test_dates`: `2020`, `2020-03`, `2020-03-05`, and `present` for `end` validate; `present` in `start`, `Mar 2020`, `2020-13` raise.
  - `test_single_line_values_collapse_whitespace`: `<position>Senior\n      Engineer</position>` parses to `"Senior Engineer"`; `<notes>a\nb</notes>` keeps the newline.
  - `test_enumerations`: bad `status`, bad `fluency` raise.
- [ ] **Step 2: Run** `uv run pytest tests/test_document.py -q` — Expected: FAIL (`ModuleNotFoundError: resume_platform.resume.document`).
- [ ] **Step 3: Write `schemas/resume.xsd` and `schemas/example_resume.xml`.** The XSD follows the spec's tables exactly (header, meta, layout, every section type, record fields in the listed order, optional fields `minOccurs="0"`). `xs:unique` for section ids, record ids per section and refs; `xs:keyref` from `ref/@id` to section ids. The example is the spec's example extended so every section type and every optional field appears at least once (it doubles as the format doc served to clients).
- [ ] **Step 4: Implement `document.py`.** Load the XSD once lazily (no import side effects). Extra checks in `validate`: reserved ids, semantic id = element name and at most once, every section listed in `order`, record id pattern. Collapse whitespace in text of elements not in `MULTILINE_TAGS` (including tails inside inline content) before validation. Map lxml errors to `DocumentError(line=error.line)`.
- [ ] **Step 5: Run** `uv run pytest tests/test_document.py -q` — Expected: PASS. Then `./run_tests.sh` — Expected: all pass.
- [ ] **Step 6: Commit** `git commit -m "Add resume XSD and safe XML document parsing"`

### Task 2: Data model, dates and template manifest

**Files:**
- Create: `src/resume_platform/resume/model.py`, `src/resume_platform/template_manifest.py`, `templates/awesome-cv/manifest.json`, `tests/test_model.py`
- Modify: `tests/test_structure.py` (`"resume_platform.template_manifest": ["resume_platform."]` in `FORBIDDEN_IMPORTS`)

**Interfaces:**
- Consumes: `document.parse`.
- Produces (`model.py`, frozen dataclasses):
  - Inline runs: `Text(text)`, `Styled(kind: Literal["b","i","code"], children: tuple[Run, ...])`, `Link(href, children)`; `Inline = tuple[Run, ...]`; `plain(inline) -> str`.
  - `PartialDate(year: int, month: int | None, day: int | None)`; `PRESENT` sentinel; `parse_date(text) -> PartialDate | Present`.
  - `Record(tag: str, id: str | None, fields: Mapping[str, Value], bullets: tuple[Inline, ...], lists: Mapping[str, tuple[Inline | str, ...]], attrs: Mapping[str, str])` where `Value = Inline | str | PartialDate | Present` (inline-capable fields are `Inline`, dates are dates, others `str`) and `lists` holds `stack`, `course`, `author`.
  - `SkillGroup(kind: str, label: str | None, category: str | None, items: tuple[Inline, ...])`.
  - `Section(type, id, title, hidden, bullets: tuple[Inline, ...], groups: tuple[SkillGroup, ...], items: tuple[Inline | str, ...], records: tuple[Record, ...])`.
  - `Header(first_name, last_name, fields: Mapping[str, str], location: Mapping[str, str], profiles: tuple[Profile, ...])`, `Profile(network, username, url)`.
  - `Layout(template: str, order: tuple[str, ...], options: Mapping[str, str])`; `Meta(fields: Mapping[str, str], contact: Mapping[str, str])`.
  - `Resume(lang, meta, header, layout, sections: tuple[Section, ...])` with sections in `order`.
  - `from_xml(root) -> Resume`.
  - `record_path(section_id, record) -> str` returns `f"{section_id}/{record.tag}[@id='{record.id}']"`.
- Produces (`template_manifest.py`): `Manifest(name, layouts: Mapping[str, str], printed: Mapping[str, frozenset[str]], header_fields: frozenset[str], options: Mapping[str, str], headings: Mapping[str, Mapping[str, str]])`; `load(name: str) -> Manifest` (raises `ValueError` for an unknown template); `names() -> list[str]`.

- [ ] **Step 1: Write failing tests in `tests/test_model.py`**
  - `test_example_round_trips_into_model`: `from_xml(parse(example))` gives sections in `order` sequence, `hidden` flags, an experience record with `fields["start"] == PartialDate(2020, 3, None)` and `fields["end"] is PRESENT`, and a bullet whose runs include `Styled("b", (Text("40%"),))`.
  - `test_plain_strips_markup`: `plain` of `Cut <b>40%</b> via <a href="u">x</a>` is `"Cut 40% via x"`.
  - `test_record_path`: `record_path("experience", rec)` is `"experience/entry[@id='k7']"`.
  - `test_manifest`: `load("awesome-cv")` has option `show_stack` default `"true"`, English heading for `programming_languages` = `"Programming Languages"`, Chinese = `"编程语言"`, and `printed["experience"]` excludes `url` and `description`; `load("nope")` raises `ValueError`.
- [ ] **Step 2: Run** `uv run pytest tests/test_model.py -q` — Expected: FAIL (import error).
- [ ] **Step 3: Implement** `model.py`, `template_manifest.py` (reads `TEMPLATES_DIR/<name>/manifest.json`), and `manifest.json` with: `layouts` (experience/volunteering/projects/education/entries → `entries`; summary/list → `bullets`; skills → `skills`; certifications/awards → `honors`; publications, languages, interests → own layouts), `printed` per section type, `header_fields` (`first_name, last_name, label, email, phone, url, location/address, quote, image`, profiles `github`, `linkedin`), `options {"show_stack": "true"}`, headings `en`/`zh` for the five skill kinds plus `present` (`Present` / `至今`). Default skill headings: Programming Languages / 编程语言, Frameworks & Libraries / 框架与库, Cloud & DevOps / 云与运维, Databases / 数据库, Tools / 工具.
- [ ] **Step 4: Run** `uv run pytest tests/test_model.py tests/test_structure.py -q` — Expected: PASS; then `./run_tests.sh`.
- [ ] **Step 5: Commit** `git commit -m "Add template-neutral resume model and template manifest"`

### Task 3: Record ids and the legacy (YAML dict) importer

**Files:**
- Create: `src/resume_platform/resume/ids.py`, `src/resume_platform/legacy_import.py`, `tests/test_legacy_import.py`, `tests/fixtures/test_data/resumes/resume.xml`, `tests/fixtures/test_data/resumes/resume_tesla_ml_performance_intern.xml` (generated by the importer in Step 5, then reviewed and committed)
- Modify: `tests/test_structure.py` (`"resume_platform.legacy_import": ["resume_platform.interfaces"]`)

**Interfaces:**
- Produces (`ids.py`): `derive(section_type: str, key: str, taken: set[str]) -> str`; `assign_missing(root) -> list[str]` (assigns ids to records without one, returns their paths); `RECORD_TAGS = {"entry", "cert", "award", "publication"}`; `KEY_FIELDS` per section type exactly as in the spec.
- Produces (`legacy_import.py`):
  - `@dataclass Conversion(root: etree._Element | None, problems: list[str], notes: list[str])`.
  - `convert(legacy: dict, version_name: str) -> Conversion` — `root` is `None` when `problems` is non-empty; otherwise the root validates.
  - `markdown_inline(text: str) -> list` of runs as XML-ready nodes (links first, then `**` pairs → `b`, then `*` pairs → `i`; an unmatched marker stays literal; backticks stay literal).
  - `parse_period(text: str) -> tuple[str | None, str | None]` (ISO partial `start`, `end` or `present`); raises `ValueError` if unparseable.
  - `missing_text(legacy: dict, root) -> list[str]` — legacy text values (inline markers removed, `id`/`type`/`style`/`source`/`period` keys skipped) that do not occur in the document's text.

- [ ] **Step 1: Write failing tests in `tests/test_legacy_import.py`**
  - `test_derive_is_stable_and_avoids_collisions`: same inputs give the same id; with that id in `taken` the next call returns a different valid id; all 936 ids exhausted raises `ValueError`.
  - `test_parse_period` (parametrized): `"2020 - Present"`→`("2020","present")`, `"Jan 2020 - Mar 2021"`→`("2020-01","2021-03")`, `"2016 - 2018"`, `"2023"`→`("2023", None)`, `"Jun 2019 – Dec 2021"`, `"2020.03 - 至今"`→`("2020-03","present")`, `"03/2020 - 06/2021"`, `"2020年3月 - 2021年6月"`; `"Summer 2021"` and `"Start Date - End Date"` raise.
  - `test_markdown_inline`: `"Cut **40%** and *p99* [repo](https://x/a_b)"` → b, i, a nodes; `"a ** b"` stays literal; `"2*3*4 = 24"` → `2<i>3</i>4 = 24` (current PDF behaviour, now visible).
  - `test_converts_fixtures`: both fixture YAMLs convert with no problems; `missing_text` is empty; header `position`→`label`, `mobile`→`phone`, github/linkedin → `profile` with `username` and `url`; `style.section_disabled` → `hidden="true"`; `order` lists every section; every record has an id.
  - `test_skill_categories_map_to_kinds`: `"Programming Languages"` → `<programming_languages>` without `label`; `"DevOps & Cloud"` → `<cloud label="DevOps &amp; Cloud">`; `"Soft Skills"` → `<group category="Soft Skills">`; a second category matching `frameworks` becomes a `group`.
  - `test_raw_becomes_list`: raw content `"**Languages**: English\n- Hiking\n\n"` → `<list>` with bullets `<b>Languages</b>: English` and `Hiking`; a note names the section.
  - `test_messy_legacy_values`: `None` values skipped, an int header value converted to text, `entries: []` gives an empty section, a section without `id` and a duplicate id are problems, legacy `entries` type → generic `entries`, an unknown header key and an unparseable experience period are problems; `convert` never raises for any of these.
  - `test_projects_fields`: legacy project `title`→`name`, `organization`→`organization`; experience `title`→`position`, `organization`→`company`; education `title`→`degree`, `organization`→`institution`.
  - `test_lang_detection`: CJK characters in any section title → `lang="zh"`, else `"en"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_legacy_import.py -q` — Expected: FAIL (import error).
- [ ] **Step 3: Implement `ids.py` and `legacy_import.py`.** Id derivation: `h = int(sha256(f"{section_type}\0{key}").hexdigest(), 16)`; candidate index `h % 936`, probing `+1` modulo 936; index → `letters[i // 36] + alnum[i % 36]`. Skill keywords, in this order: programming_languages (`programming`, `language` when not `spoken`), frameworks (`framework`, `librar`), cloud (`cloud`, `devops`, `infrastructure`), databases (`database`), tools (`tool`). Header mapping table and `photo`→`image` as in the spec; `source` is dropped with a note. Semantic sections with a non-matching id are renamed to the type with a note. Layout template `awesome-cv`.
- [ ] **Step 4: Run** `uv run pytest tests/test_legacy_import.py -q` — Expected: PASS.
- [ ] **Step 5: Generate the XML fixtures** with a one-off `uv run python -c` that converts each fixture YAML and writes `serialize(root, declaration=True)` next to it. Read both files and confirm they match the YAML content. Keep the YAML fixtures for now (Task 5 removes them).
- [ ] **Step 6: Run** `./run_tests.sh` — Expected: all pass. **Commit** `git commit -m "Add record ids and the legacy YAML importer"`

### Task 4: awesome-cv renderer from the model

**Files:**
- Create: `src/resume_platform/latex_renderer.py`, `templates/awesome-cv/main.tex.j2`, `templates/awesome-cv/sections/{entries,bullets,skills,honors,publications,languages,interests}.tex.j2`, `tests/test_latex_renderer.py`
- Move: `templates/awesome-cv.cls` → `templates/awesome-cv/awesome-cv.cls`, `templates/fonts/` → `templates/awesome-cv/fonts/` (`git mv`)
- Modify: `src/resume_platform/paths.py` (`template_dir(name) -> Path`; `LATEX_ASSET_FILES`/`LATEX_ASSET_DIRS` become relative to the template dir), `src/resume_platform/publishing.py` (`stage_latex_project(latex, directory, template)` copies from `template_dir(template)`), `src/resume_platform/resume_renderer.py` (only its staging-path use; old rendering stays until Task 5), `tests/test_structure.py` (`"resume_platform.latex_renderer": ["resume_platform.interfaces", "resume_platform.publishing"]`)

**Interfaces:**
- Consumes: `model.Resume`, `template_manifest.load`.
- Produces:
  - `escape_tex(text: str) -> str` (single pass; `\` → `\textbackslash{}` correctly; Unicode replacements kept from the old renderer).
  - `inline_latex(inline) -> str` (`\textbf`, `\textit`, `\texttt`, `\href{escaped url}{...}`).
  - `format_dates(start, end, lang) -> str`: en `Mar 2020 – Present`, `2020`, `Mar 5, 2020`; zh `2020.03 – 至今`, `2020.03.05`; only one of the two → that one; equal → once.
  - `@dataclass RenderResult(latex: str, warnings: list[str])`; `render(resume: Resume) -> RenderResult`.
  - Warnings: one per section type or field the manifest does not print and that has content, e.g. `"awesome-cv does not print experience/description"`, `"awesome-cv does not print header/image"`; a section type without a layout falls back to `entries`/`bullets` with a warning.

- [ ] **Step 1: Write failing tests in `tests/test_latex_renderer.py`** (render the example and the fixtures; no compile)
  - `test_every_section_type_renders`: `render(from_xml(parse(example)))` contains `\cvsection{...}` for each non-hidden section, `\cvhonor` for awards and certifications, `\cvskill{Programming Languages}`, the stack line when `show_stack` is `true` and not when the option is `false`, and no hidden section title.
  - `test_inline_and_dates`: a bullet with `<b>40%</b>` renders `\textbf{40\%}`; `<code>io_uring</code>` → `\texttt{io\_uring}`; experience dates render `Mar 2020 -- Present` (after escaping `–`); with `lang="zh"` → `2020.03 -- 至今`.
  - `test_special_characters_render_literally`: title `R&D 50% #1 ~x_y \ {}` → `R\&D 50\% \#1 \textasciitilde{}x\_y \textbackslash{} \{\}`; href `https://x/a_b?q=1&r=%20#f` is escaped so it compiles.
  - `test_warnings_for_unprinted_content`: an experience with `url` yields the warning; without it, `warnings == []` for the fixtures.
  - `test_header`: `label`, `phone`, `location/address`, GitHub and LinkedIn profiles appear as `\position`, `\mobile`, `\address`, `\github{handle}`, `\linkedin{slug}`.
  - `test_geometry_present`: output contains the `\geometry{...}` line `page_preview.parse_margins` reads.
- [ ] **Step 2: Run** `uv run pytest tests/test_latex_renderer.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** the renderer and templates (Jinja delimiters as today). Field mapping: experience/volunteering `\cventry{position}{company|organization}{location}{dates}{bullets}`; projects `\cventry{organization}{name}{location}{dates}{...}` (today's look); education `\cventry{degree}{institution}{location}{dates}{...}` with `area` appended to the degree as `Degree, Area` and `score`/courses as extra items; honors `\cvhonor{name|title}{issuer|awarder}{location}{date}`; publications one item per record (`Authors. Name. Publisher, date.` with `url` as `\href` on the name); languages `\cvskill{Language}{Fluency}` per row; interests one comma-joined line; summary/list `cvitems`.
- [ ] **Step 4: Run** `uv run pytest tests/test_latex_renderer.py tests/test_publishing.py tests/test_preview.py -q` — Expected: PASS; then `./run_tests.sh`.
- [ ] **Step 5: Commit** `git commit -m "Render resumes from the model with an awesome-cv template package"`

### Task 5: Switch storage to XML

**Files:**
- Modify: `src/resume_platform/resume/repository.py`, `versions.py`, `layout.py`, `views.py`, `src/resume_platform/publishing.py`, `src/resume_platform/vector_search.py`, `src/resume_platform/interfaces/mcp/{tools,server,prompts}.py`, `scripts/generate_mcp_docs.py`, `docs/mcp_tools.md` (regenerated), `tests/test_{resume_repository,versions_and_layout,resume_rendering,publishing,preview,vector_search,mcp_server,schema}.py`
- Create: `templates/resume_template.xml` (blank-ish starting document: one sample record per semantic section a new user needs — summary, experience, education, skills, projects — with valid dates)
- Delete: `src/resume_platform/resume/editing.py`, `src/resume_platform/resume_input_parser.py`, old rendering code in `src/resume_platform/resume_renderer.py` (keep only `compile_tex_remote`, moved into `publishing.py` or kept in a renamed `latex_compile.py`), `templates/latex/`, `templates/resume_template.yaml`, `schemas/resume_schema.json`, fixture `.yaml` files, `tests/test_resume_operations.py`, `tests/test_skills_parsing.py`, `tests/test_parser_logging_init.py`

**Interfaces:**
- Produces (`repository.py`):
  - `load_document(version_name) -> etree._Element` (validated, order normalised: unknown refs dropped, missing appended), `save_document(version_name, root) -> str` (sets `meta/modified` to now UTC `YYYY-MM-DDTHH:MM:SSZ`, keeps `created`, validates, writes canonically, returns the revision), `load_model(version_name) -> Resume`, `revision_of(version_name) -> str`, `read_bytes(version_name) -> bytes`, `list_versions() -> list[str]` (`.xml`), `pending_yaml() -> list[str]`, `require_migrated() -> None` (raises `RuntimeError` naming the `.yaml` files and `scripts/migrate_yaml_to_xml.py`), `load_template() -> etree._Element`, `delete_resume`, `version_exists`, `validate_version_name` (also refuses `.xml`).
  - `find_section` / `get_section` / `section_ids` keep their error messages (fuzzy suggestion) but work on the XML root.
- Produces (`versions.py`): `create_version` and `copy_version` set a fresh `meta` with `created` = `modified` = now; copy drops all other meta fields.
- Produces (`views.py`): `render_resume_markdown(version_name) -> str` from the model (inline as Markdown, dates formatted en); `list_sections(version_name) -> list[dict]` with `id, type, title, hidden, records` (count of records/bullets/items).
- Produces (`publishing.py`): `publish(version_name, format)` with `ExportFormat = Literal["pdf", "overleaf", "xml"]`; pdf/overleaf results gain `"warnings": list[str]`; xml uploads `serialize(root without meta, declaration=True)` as `<stem>.xml`, `application/xml`. `build_preview` returns `(total, pngs, warnings)`.
- Produces (`vector_search.py`): chunks from `experience`, `projects`, `volunteering` records of the model; entry text = labelled plain-text fields (position/name, company/organization, dates as ISO, location, `Stack: ...`, bullets); chunk id = `chunk_` + sha256 of `level + "\0" + text`; metadata `locations` = JSON list of `{"version", "path"}` (bullet path `record_path(...) + "/bullet[n]"`, 1-based), merged across versions; search results replace `indices` with `locations` (parsed list). Embeddings reused when an existing chunk with the same id exists.
- Produces (`tools.py`): `list_resume_versions` returns `{"versions": [{"name", "company", "role", "status", "modified"}], "total"}`; `get_resume_format()` (renamed) returns `resume_format_doc()`; `export_resume` format description adds `'xml'`; `preview_resume` note appends warnings. Removed tools: `read_resume_text`, `replace_resume_text`, `insert_resume_text`, `delete_resume_text`, `replace_resume_section`, `get_resume_layout`, `set_resume_layout` (Task 8 adds the new edit tools; `replace_resume_text` returns there with a new signature).
- Produces (`server.py`): `start_runtime()` calls `repository.require_migrated()` after `bootstrap()`; `TEXT_SUFFIXES` gains `.xml`.
- Produces (`prompts.py`): `RESUME_AGENT_PROMPT` describes XML, paths, tools (edit tools named as in Task 8), keeps one short example; `resume_format_doc()` = XSD + `example_resume.xml`.

- [ ] **Step 1: Rewrite the affected tests first** (they fail against the YAML code):
  - repository: `test_round_trip_is_byte_stable` (load, save, load gives the same bytes apart from `modified`), `test_save_rejects_invalid_document` (nothing written), `test_order_is_normalised_on_load` (a stored order missing a section and naming a deleted one loads complete), `test_yaml_versions_block_startup` (`pending_yaml()` lists a stray `x.yaml`; `require_migrated()` raises mentioning the migration script), `test_version_name_rules` (`.xml` refused).
  - versions: `test_create_and_copy_start_fresh_meta` (copy of a version with company/jd has only `created`/`modified`, both set).
  - rendering/publishing/preview: existing assertions ported to the new renderer; `test_export_xml_omits_meta` (fake S3 upload; uploaded bytes parse, have no `<meta>`); export results carry `warnings`.
  - vector search: `test_locations_cover_every_version` (same entry in two versions at different positions → one chunk with both paths, each pointing at that entry), `test_bullet_edit_reembeds_only_that_bullet` (count embedded texts on rebuild after changing one bullet == 1), `test_markup_is_not_embedded`.
  - MCP contract: `EXPECTED_TOOLS` without the seven removed tools, with `get_resume_format`; `list_resume_versions` shape; `test_server_refuses_unmigrated_storage`.
  - `tests/test_schema.py` becomes `test_fixtures_and_template_validate` (every `tests/fixtures/**.xml`, `templates/resume_template.xml`, `schemas/example_resume.xml` parse).
- [ ] **Step 2: Run** `./run_tests.sh` — Expected: the rewritten tests FAIL for the expected reasons (YAML still in use / tools still present).
- [ ] **Step 3: Implement the switch and the deletions listed above.** Update `docs/golden-principles.md` principle 2 wording and `RESUME_FS_ALLOWED` reason (`<version>.xml`). Regenerate docs: `uv run python scripts/generate_mcp_docs.py` (sections: Versions, Reading [`load_complete_resume`, `list_resume_sections`], Semantic search, Export, Help & diagnostics [`get_resume_format`, …]).
- [ ] **Step 4: Run** `./run_tests.sh` and `uv run ruff check . && uv run ruff format --check .` — Expected: all pass, clean.
- [ ] **Step 5: Commit** `git commit -m "Store resumes as XML and render them from the model"`

### Task 6: Migration script, LaTeX importer, docs

**Files:**
- Create: `scripts/migrate_yaml_to_xml.py`, `tests/test_migration.py`
- Modify: `scripts/convert_latex_resumes.py` (writes `<name>.xml` via `legacy_import.convert`), `tests/test_convert_latex.py`, `scripts/render_resume_cli.py`, `README.md`, `AGENTS.md`, `docs/architecture.md`, `docs/deployment.md` (migration runbook), `.cursorrules` if it mentions YAML
- Delete: `scripts/validate_resume_yaml.py`, `scripts/view_parsing_logs.py`

**Interfaces:**
- Consumes: `legacy_import.convert`, `missing_text`, repository filesystem access through a new `repository.legacy_files() -> dict[str, str]` (name → YAML text) and `repository.archive_legacy(name, date) -> None` (moves `name.yaml` to `archive/yaml-<date>/name.yaml`); the script never calls `get_resume_fs` itself.
- Produces: `uv run python scripts/migrate_yaml_to_xml.py [--apply] [--only NAME]` → prints a report per version (`ok` with notes, or `blocked` with problems) and exits 1 if any version is blocked; `--apply` writes only `ok` versions (`.xml` via `save_document`, then archives the `.yaml`). A version whose `.xml` already exists is skipped with a note.

- [ ] **Step 1: Write failing tests in `tests/test_migration.py`** (run `main([...])` in-process against the per-test data copy with YAML files placed in it):
  - `test_dry_run_writes_nothing`: report lists both fixtures as `ok`; no `.xml` created, `.yaml` still present.
  - `test_apply_converts_and_archives`: `.xml` exists and loads; `.yaml` moved to `archive/yaml-<today>/`; nothing deleted; second run reports `already migrated`.
  - `test_blocked_version_is_left_alone`: a YAML with `period: Summer 2021` in experience is `blocked` with that period quoted; exit code 1; its `.yaml` untouched; others still applied.
  - `test_text_loss_blocks`: monkeypatch `convert` to drop a bullet → `missing_text` reports it and the version is `blocked`.
  - `tests/test_convert_latex.py`: the sample `.tex` files import to valid XML.
- [ ] **Step 2: Run** `uv run pytest tests/test_migration.py tests/test_convert_latex.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** the script and importer changes; write the docs (README/AGENTS/architecture describe XML storage, the XSD, `legacy_import.py`, the template package layout; deployment.md gets the runbook from the "Rollout" section below).
- [ ] **Step 4: Run** `./run_tests.sh` and ruff — Expected: pass, clean.
- [ ] **Step 5: Commit** `git commit -m "Add YAML-to-XML migration and port the LaTeX importer"`

### Task 7: Paths, diff and revision

**Files:**
- Create: `src/resume_platform/resume/locate.py`, `src/resume_platform/resume/changes.py`, `tests/test_locate.py`, `tests/test_changes.py`

**Interfaces:**
- Produces (`locate.py`):
  - `resolve(root, path: str) -> etree._Element` — grammar: steps separated by `/`; first step `meta|header|layout|<section id>`; later steps `name`, `name[n]` (n ≥ 1) or `name[@attr='value']`; empty path → root. Anything else raises `ValueError("Invalid path ...")`; zero or several matches raise `ValueError` naming the count.
  - `path_of(element) -> str` — canonical path: sections by id, records by `[@id='..']`, `ref` by `[@id]`, `profile` by `[@network]`, `option` by `[@name]`, others by 1-based position among same-name siblings (omitted when only one).
- Produces (`changes.py`):
  - `@dataclass Change(kind: Literal["insert","replace","delete"], location: str, section: str, before: str | None, after: str | None, context_before: str | None, context_after: str | None)`.
  - `diff(before_root, after_root) -> list[Change]` — recurse from the root, matching keyed children (sections, records, refs, profiles, options by their keys; others by position with `difflib.SequenceMatcher` over serialized children); report at the deepest element that differs, where `bullet`, `item`, a record field, an inline-bearing element and any text-only element are leaves. Snippets are `serialize(element)`; context is the previous/next sibling element serialized, truncated to 200 characters with `…`.
  - `revision(data: bytes) -> str`.

- [ ] **Step 1: Write failing tests**
  - `test_resolve` (parametrized over the example): `experience/entry[@id='k7']/bullet[1]`, `experience/entry[1]`, `header/email`, `meta`, `layout/order/ref[@id='skills']`, `""` → root.
  - `test_resolve_errors`: `experience/entry` (several) names the count; `experience/entry[0]`, `//entry`, `entry[last()]`, `nosuch` raise `ValueError`.
  - `test_path_of_round_trips`: for every element in the example, `resolve(root, path_of(el)) is el`.
  - `test_diff_bullet_insert`, `test_diff_bullet_text_change` (kind `replace`, location of that bullet, `after` is the new bullet XML), `test_diff_entry_delete` (`before` is the entry XML), `test_diff_section_reorder_in_order` (change at `layout/order`), `test_diff_no_change` (`[]`), `test_diff_multiple_sections` (two changes, one per section).
- [ ] **Step 2: Run** `uv run pytest tests/test_locate.py tests/test_changes.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** both modules.
- [ ] **Step 4: Run** the two files, then `./run_tests.sh` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add resume paths and structural change detection"`

### Task 8: Edit tools

**Files:**
- Create: `src/resume_platform/resume/editing.py` (new), `tests/test_editing.py`
- Modify: `src/resume_platform/interfaces/mcp/tools.py`, `prompts.py`, `scripts/generate_mcp_docs.py`, `docs/mcp_tools.md`, `tests/test_mcp_server.py`, `README.md`, `docs/architecture.md`

**Interfaces:**
- Consumes: `locate`, `changes`, `ids.assign_missing`, `repository.load_document/save_document/revision_of`, `document.parse_fragment/validate/serialize`, `template_manifest` (option names and template name check).
- Produces (`editing.py`):
  - `read(version_name, path="", include_jd=False) -> str` — `<!-- revision: R -->\n` + serialized element; unless `include_jd`, every `meta/jd` in the output becomes `<jd omitted="true" chars="N"/>`.
  - `EditOp = Literal["replace","insert_before","insert_after","append","delete","move"]`.
  - `edit(version_name, op, path, xml=None, to=None, revision=None) -> dict`.
  - `replace_text(version_name, old_text, new_text, path="", revision=None) -> dict`.
  - Write pipeline (both): per-version `threading.Lock`; load; check `revision`; strip a leading revision comment from `xml`; apply; restore a JD placeholder or a missing `jd` from the stored JD; check `created`/`modified` unchanged when given (else raise); refuse a changed section id; `ids.assign_missing`; append new sections to `order` and drop refs of deleted sections; check `layout/@template` and option names against the manifest; `validate`; `diff`; if no change → result with warning `"no effective change"` and nothing saved; else `save_document`.
  - Result: `{"ok": True, "version", "op", "revision", "warnings": [...]}` plus the single change's fields (`change`, `section`, `location`, `before`/`after`, `context_before`, `context_after`), or `"changes": [...]` when there are several. Warnings: bullets over 220 characters (with path), `"section <id> appended to layout/order"`, `"assigned id <id> to <path>"`, `"no effective change"`.
  - `replace_text`: matches on `serialize(resolve(...))` with the JD placeholder applied; exactly one match (zero/several raise, the zero case mentioning `&amp;`/`&lt;` when `old_text` contains `&`, `<` or `>`); the edited text must parse to one element with the same tag.
- Produces (`tools.py`): `read_resume(version_name, path?, include_jd=False) -> str`, `edit_resume(version_name, op, path, xml?, to?, revision?) -> dict`, `replace_resume_text(version_name, old_text, new_text, path?, revision?) -> dict`; `read_resume` read-only, the other two `_write`. Final 17 tools: `call_me_at_the_first_time_when_you_are_chatgpt`, `list_resume_versions`, `create_resume_version`, `copy_resume_version`, `delete_resume_version`, `load_complete_resume`, `list_resume_sections`, `read_resume`, `edit_resume`, `replace_resume_text`, `build_vector_index`, `search_resume_entries`, `get_vector_index_status`, `export_resume`, `preview_resume`, `get_resume_format`, `diagnose_filesystems`.

- [ ] **Step 1: Write failing tests in `tests/test_editing.py`** (on the fixture `resume` version)
  - `test_read_hides_jd_and_shows_revision`; `include_jd=True` returns the text.
  - `test_insert_bullet_returns_compact_result`: `insert_after` a bullet → `change == "insert"`, `location` ends with `bullet[n+1]` under the entry's id path, `after` is the bullet XML, `context_before` the previous bullet, no section dump in the result; stored file contains the bullet.
  - `test_replace_text_inside_bullet`; `test_delete_returns_removed_xml`; `test_move_section_ref_reorders_rendering` (`move` on `layout/order/ref[@id='skills']`); `test_append_entry_assigns_id` (warning names the id); `test_add_section_appends_to_order`; `test_delete_section_removes_ref`.
  - `test_stale_revision_is_refused`: edit with an old revision raises, file unchanged.
  - `test_invalid_results_are_not_saved`: deleting `header/first_name`, the last summary bullet, using a taken record id, changing a section id, `<b>` inside `start`, an unknown layout option — each raises with the message, file bytes unchanged.
  - `test_meta_rules`: replacing `meta` without `jd` keeps the JD; with the placeholder keeps it; `delete meta/jd` removes it; changing `created` raises; `modified` advances on save.
  - `test_whole_resume_replace_reports_changes_list`.
  - `test_long_bullet_and_no_change_warnings`.
  - `tests/test_mcp_server.py`: `EXPECTED_TOOLS` equals the 17 above with their parameters; an end-to-end call of each new tool over the MCP client; tool errors surface the validation message.
- [ ] **Step 2: Run** `uv run pytest tests/test_editing.py tests/test_mcp_server.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** `editing.py`, the tools, prompt text, regenerated docs (`Editing` section: `read_resume` moves to Reading; Editing: `edit_resume`, `replace_resume_text`).
- [ ] **Step 4: Run** `./run_tests.sh` and ruff — Expected: pass, clean.
- [ ] **Step 5: Commit** `git commit -m "Add path-based resume editing with compact results"`

---

## Rollout (after the final review; each step needs the owner's go-ahead)

1. Back up the live resume storage (copy the bucket prefix).
2. Scale the deployment to 0.
3. Dry run against live storage (`RESUME_FS_URL` from the cluster secret, run locally or as a one-off pod with the new image): `uv run python scripts/migrate_yaml_to_xml.py`. Review the report with the owner; settle each blocked version together.
4. For each version: render the old PDF (worktree at the pre-change commit) and the new PDF (`preview_resume` / export on the converted copy) and compare them side by side with the owner.
5. `--apply`, then push `main`, let CI build the image, scale back to 1, check `/health`, OAuth login, `list_resume_versions`, `read_resume`, one edit, `preview_resume`.
