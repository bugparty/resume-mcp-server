# Design: XML resume storage, semantic sections and path-based editing

Status: proposed 2026-12-05.

## Intent

1. Stop edits from losing or corrupting resume content. The Markdown edit
   view cannot express every stored value, and its parser silently drops what
   it does not recognise (verified: continuation lines, `*`/`•` bullets,
   entries with an empty organization, project locations, `Acme (Labs)`,
   ` — ` in titles, commas inside skill items, a short invalid section
   clearing the whole section).
2. One format end to end. Resumes are stored, edited and validated as XML
   against one XSD, which is also the format documentation for clients.
3. Model what the content is, not how one template prints it. The data must
   serve future templates (other LaTeX classes, HTML). The XML itself is the
   exchange format: there is no JSON Resume or other export format.
4. Edit by path and return only what changed.
5. Record what each version was made for and when it was created and
   changed.

Non-goals: page-count warnings (a compile per edit), JD-to-resume matching
(enabled by this design, built later), ids for bullets, a second template
(the model makes it possible; it is not built now), JSON Resume support.

## Approaches considered

- **Strict Markdown view over YAML.** Needs invented escaping and empty-slot
  rules; the format stays implicit.
- **CommonMark parser.** Does not understand the entry headings; reads
  `- # of users` or `- 2019. ...` as structure.
- **XML edit view over YAML storage.** Keeps a conversion layer between two
  formats; inline formatting would need its own escaping in YAML.
- **XML storage with an XSD (chosen).** No conversion layer; fields, ids,
  layout and inline formatting are explicit; `xs:unique` and `xs:keyref`
  check ids and the order list. Validated with `lxml` (new dependency).
  YAML storage, the JSON schema and the Markdown parser are removed.
- **Field meanings** follow common resume practice (JSON Resume was used as
  a checklist of fields), with snake_case element names. No conversion to or
  from JSON Resume is kept or tested.

## The document

One file per version, `<version_name>.xml`, in the resume filesystem.

```xml
<resume lang="en">
  <meta>
    <created>2026-11-02T18:04:00Z</created>
    <modified>2026-12-05T09:12:44Z</modified>
    <company>Google</company>
    <role>Senior Software Engineer, Infra</role>
    <job_url>https://careers.google.com/jobs/123</job_url>
    <status>applied</status>
    <applied_date>2026-12-01</applied_date>
    <contact><name>Jane Roe</name><email>jane@google.com</email></contact>
    <notes>Referred by ...</notes>
    <jd>Full job description ...</jd>
  </meta>
  <header>
    <first_name>Test</first_name><last_name>User</last_name>
    <label>Software Engineer</label>
    <email>test@example.com</email><phone>+1 555 0100</phone>
    <url>https://example.com</url>
    <location><city>San Francisco</city><region>CA</region><country_code>US</country_code></location>
    <profile network="github" username="testuser" url="https://github.com/testuser"/>
  </header>
  <layout template="awesome-cv">
    <order><ref id="summary"/><ref id="experience"/><ref id="skills"/></order>
    <option name="show_stack" value="true"/>
  </layout>
  <summary id="summary" title="Summary"><bullet>...</bullet></summary>
  <experience id="experience" title="Work Experience">
    <entry id="k7">
      <position>Eng — Infra</position>
      <company>Acme (Labs)</company>
      <start>2020-03</start><end>present</end>
      <stack><item>Go</item><item>Kubernetes</item></stack>
      <bullet>Cut p99 latency <b>40%</b> with <code>io_uring</code>.</bullet>
    </entry>
  </experience>
  <skills id="skills" title="Technical Skills">
    <programming_languages><item>Python</item><item>C++</item></programming_languages>
    <cloud label="DevOps &amp; Cloud"><item>AWS</item></cloud>
    <group category="Domain"><item>Distributed systems</item></group>
  </skills>
</resume>
```

### Header

`first_name`, `last_name` (required); optional `label` (headline title),
`email`, `phone`, `url`, `image`, `location` (`address`, `postal_code`,
`city`, `region`, `country_code`, all optional), `profile*` (`network`
required, `username` and `url` optional), `quote`. A template prints what it
supports.

### Section types

Semantic types appear at most once per resume, and their `id` equals the
element name. The generic `list` and `entries` may repeat, with any id.

| Type | Records and fields |
|------|--------------------|
| `summary` | `bullet+` |
| `experience` | `entry*`: `position`, `company`, `location?`, `url?`, `description?`, `start`, `end?`, `stack?`, `bullet*` |
| `volunteering` | `entry*`: `position`, `organization`, `location?`, `url?`, `start`, `end?`, `stack?`, `bullet*` |
| `projects` | `entry*`: `name`, `role?`, `organization?`, `location?`, `url?`, `start?`, `end?`, `stack?`, `bullet*` |
| `education` | `entry*`: `degree`, `area?`, `institution`, `location?`, `score?`, `start?`, `end?`, `course*`, `bullet*` |
| `skills` | any of `programming_languages`, `frameworks`, `cloud`, `databases`, `tools` (each at most once, optional `label`) and `group category="..."`; each holds `item+` |
| `certifications` | `cert*`: `name`, `issuer?`, `date?`, `expires?`, `credential_id?`, `url?` |
| `awards` | `award*`: `title`, `awarder?`, `date?`, `location?`, `summary?` |
| `publications` | `publication*`: `name`, `author*`, `publisher?`, `date?`, `url?`, `summary?` |
| `languages` | `language*`, text, with `fluency`: `native`, `fluent`, `professional`, `conversational`, `basic` |
| `interests` | `item+` |
| `list` (generic) | `bullet+` |
| `entries` (generic) | `entry*`: `title`, `organization?`, `location?`, `start?`, `end?`, `bullet*` |

Every section has `id` and `title`; `hidden="true"` hides it. A skill
group's `label` overrides the heading the template would print for it.

### Dates

`start`, `end`, `date`, `expires` hold `YYYY`, `YYYY-MM` or `YYYY-MM-DD`;
`end` may also be `present`. Templates format them (`Mar 2020 – Present`,
`2020.03 – 至今`) according to `lang`. There is no free-text date.

### Inline formatting

`<b>`, `<i>`, `<code>` and `<a href>` are allowed in `bullet`, skill `item`s
and an entry's headline and organization fields (`position`, `company`,
`organization`, `name`, `degree`, `institution`, `title`). They may nest,
except `a` in `a`. Everywhere else markup is a validation error.

### Layout

- `template` names the template this version renders with; `awesome-cv` is
  the only one now.
- `order` lists every section exactly once: refs name existing sections
  (`xs:keyref`), none repeats (`xs:unique`), and the server checks none is
  missing. Adding a section appends it to `order` with a warning; deleting a
  section removes its ref. Sections are written in `order` sequence.
- `option` elements carry template settings; each template declares the
  options it has and their defaults, and an unknown option is a validation
  error. `show_stack` is the only one now.
- `hidden` stays a section attribute.

### Identifiers

- Section ids match `[a-z][a-z0-9_]*`, are unique, and are not `meta`,
  `header` or `layout`, because a path starts with them. Section ids cannot
  change; replacing a section with a different id raises.
- Records (`entry`, `cert`, `award`, `publication`) carry a 2-character id,
  unique within their section: a letter, then a letter or digit. It is
  derived once from the record's type and key fields (experience: position +
  company; projects: name; education: degree + institution; cert: name +
  issuer; award: title + awarder; publication: name), moving to the next
  free value on a collision, and never recomputed, so the same experience
  has the same id in every version. A record inserted without an id gets
  one; a given id must be valid and free.

### Meta

- All optional. `created` and `modified` are UTC timestamps kept by the
  server: a write may omit or repeat them, a different value raises, and
  `modified` changes on every write. Migrated versions have no `created`.
- `status`: `draft`, `applied`, `interviewing`, `offer`, `rejected`,
  `withdrawn`. `applied_date` is an `xs:date`, `job_url` an `xs:anyURI`.
- Creating or copying a version starts a fresh meta (only the timestamps): a
  copy is usually for a different job.
- `jd` is returned only with `include_jd=true`; otherwise it reads as
  `<jd omitted="true" chars="5321"/>`. A written placeholder, or a `meta`
  without `jd`, keeps the stored JD; it changes only through a real `<jd>` or
  `delete` on `meta/jd`.

### Parsing and storage rules

- Anything outside the schema is an error with its line number, and nothing
  is saved: unknown elements or attributes, stray text, comments other than
  the revision comment, DOCTYPE or entities. The parser resolves no
  entities, loads nothing from the network and rejects inputs over 1 MB.
- Line breaks inside single-line values collapse to one space; `notes`,
  `jd`, `description` and `summary` keep them.
- The server writes a canonical form (UTF-8, two-space indent) and validates
  on every load and save. Version names are unchanged; a name ending in
  `.xml` is refused.

## Rendering and templates

- The XML is first turned into a template-neutral data model; every template
  (the awesome-cv LaTeX one now, others later) renders from that model, never
  from the XML or from another template's helpers.
- Each template has a manifest: the section types and fields it prints, its
  options with defaults, and its default headings per `lang`.
- Content a template does not print (for awesome-cv, e.g. an experience
  `url` or `description`, `image`) is reported in the `warnings` of
  `export_resume` and `preview_resume`, so the client knows it is missing
  from the output. A section type without a layout falls back to the generic
  entries or list layout, also with a warning.
- awesome-cv: certifications and awards use `cvhonor`; `list` uses the
  summary layout; volunteering and `entries` use the entries layout;
  publications, languages and interests get small templates. Inline
  elements become `\textbf`, `\textit`, `\texttt`, `\href`; all text goes
  through one escaping function (fixing today's `\` →
  `\textbackslash\{\}` bug).

## Paths

`experience/entry[@id='k7']/bullet[3]`, `experience/entry[2]`, `meta/jd`,
`header/email`, `layout/order`.

- The first step is `meta`, `header`, `layout` or a section id. Later steps
  are `name`, `name[n]` (1-based) or `name[@attr='value']`. Nothing else of
  XPath is accepted. The empty path is the whole resume.
- A path must select exactly one element; the error says how many matched.
- Results report record paths by id, so they survive inserts elsewhere.

## Tools (21 → 17)

- `read_resume(version_name, path?, include_jd=false)`: XML of the element,
  preceded by `<!-- revision: ... -->`.
- `edit_resume(version_name, op, path, xml?, to?, revision?)`: `replace`
  (same element name), `insert_before`, `insert_after`, `append` (as last
  children), `delete`, `move` (just before sibling `to`, or last). The
  result is validated as a whole; on any error nothing is saved.
- `replace_resume_text(version_name, old_text, new_text, path?, revision?)`:
  one exact snippet within the element's XML; empty `new_text` deletes.
- `list_resume_sections`: id, type, title, hidden, record count.
- `list_resume_versions`: name, company, role, status, modified.
- `get_resume_format` replaces `get_resume_yaml_format`: the XSD and the
  example above. The agent prompt keeps the example and drops the per-type
  Markdown reference.
- `load_complete_resume` stays a read-only Markdown preview, rendered from
  the data model.
- Removed: `read_resume_text`, `insert_resume_text`, `delete_resume_text`,
  `replace_resume_section`, `get_resume_layout`, `set_resume_layout`.
- `export_resume` gains `format="xml"`: the stored document with `meta`
  removed, uploaded like the other formats. `meta` stays out because the
  link is public and meta holds the JD, contacts and notes.
- Unchanged: version management, preview, search and diagnostics.

## Edit results

```json
{"ok": true, "version": "test_claude_edit", "section": "projects",
 "op": "insert_after", "location": "projects/entry[@id='p3']/bullet[6]",
 "context_before": "<bullet>...</bullet>",
 "after": "<bullet>Added page-image previews ...</bullet>",
 "context_after": null,
 "revision": "a1b2c3d4e5f6", "warnings": []}
```

- Snippets are XML of the saved result, usable as the next `old_text`.
- Replace and insert give `after`; delete gives `before`; move gives
  `location` and `from`. One neighbour each side, `null` at an edge.
- Changes in several places go into a `changes` list of the same fields.
- `revision` is the first 12 hex digits of the SHA-256 of the stored file.
  A given `revision` that differs raises, and nothing is saved.
- `warnings`: a bullet over 220 characters, a section appended to `order`,
  an assigned record id, or no effective change. Else `[]`.

## Vector search

- Indexes `experience`, `projects` and `volunteering` entries and their
  bullets as plain text (markup removed); entry text includes the stack.
  Record ids are not part of the text or the merge key, so identical content
  in several versions still merges.
- Results replace `indices` with `locations: [{version, path}]`, one per
  version holding the content. Today the indices come from the first version
  only and can point at the wrong entry in the others.
- Embeddings are cached by text, so editing one bullet re-embeds only that
  bullet. Every write marks the index stale, as today.

## Migration

`scripts/migrate_yaml_to_xml.py`, a dry run unless `--apply`:

1. Converts each `.yaml` version:
   - inline Markdown (`**`, `*`, `[..](..)`) to tags by the current
     renderer's rules;
   - entry `title` / `organization` to the type's fields (experience:
     position, company; projects: name, organization; education: degree,
     institution);
   - `period` to `start` / `end` (formats such as `2020 - Present`,
     `Jan 2020 - Mar 2021`, `2016 - 2018`, `2023`, `2020.03 - 至今`);
   - header keys to header fields (`position` → `label`, `mobile` →
     `phone`, `homepage` → `url`, `address` → `location/address`, `github`
     and `linkedin` → `profile`);
   - skill categories to semantic groups by keyword, keeping the original
     name as `label` when it differs, unmatched ones as `group`;
   - `raw` sections to `list`, one bullet per non-empty line;
   - record ids derived, `order` normalised, `lang` and `template` set, meta
     empty.
2. Stops a version, listing each cause, on anything it cannot place: a
   period it cannot parse, an unknown header key, a second section of a
   semantic type, an unknown type. Those are settled with the owner one by
   one.
3. Compares the LaTeX of the old and new renderers per version. Allowed
   differences: date text (when the parsed dates are equal), converted `raw`
   sections, unbalanced `*`/`**` now literal, backslash escaping. Any other
   difference fails the version.
4. With `--apply`, writes `.xml` and moves the `.yaml` to
   `archive/yaml-<date>/` in the same filesystem. Nothing is deleted.

The new server refuses to start while unmigrated `.yaml` versions exist.
Deployment: stop the service, dry-run against live storage and review the
report, apply (only with the owner's go-ahead), deploy the new image. The
vector index re-embeds once because the indexed text changes.

## Commits

1. XML storage, XSD, data model, template manifest and the awesome-cv
   renderer, migration script; YAML, JSON schema, Markdown parser and the
   old edit/layout tools removed.
2. Paths, `read_resume`, `edit_resume`, `replace_resume_text`, compact
   results, revision.
3. Meta, version listing, vector search changes.

All three ship together, after the migration.

## Left to the builder

XSD structure and type names, the data model's Python types, the manifest
format, the LaTeX look of the new sections, default skill-group headings and
the category keyword list, date display formats per `lang`, canonical
serialization details, the internal API between storage, editing and
rendering.
