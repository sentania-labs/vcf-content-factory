# Tier 2 (SDK) Management Pack Architecture

Living reference for VCF Content Factory's Tier 2 management pack
pipeline. Tier 2 uses **native Java SDK adapters** for cases MPB (Tier 1)
fundamentally can't handle.

For "is this case Tier 1 or Tier 2?" see
[`tier_decision_framework.md`](tier_decision_framework.md). For the
underlying SDK contract and design rationale, see
[`cleanroom-spec/spec/17-vcfcf-framework-design-guidance.md`](cleanroom-spec/spec/17-vcfcf-framework-design-guidance.md)
(framework design) and
[`cleanroom-spec/spec/15-tier2-handoff-for-vcf-cf.md`](cleanroom-spec/spec/15-tier2-handoff-for-vcf-cf.md)
(adapter authoring view). For the behavioral contract the framework
implements, see
[`cleanroom-spec/spec/19-adapterbase-behavioral-contract.md`](cleanroom-spec/spec/19-adapterbase-behavioral-contract.md).

## Three-layer stack (v2)

```
Layer 3: Per-adapter code (Claude-generated, ~200–600 lines)
         class SynologyAdapter extends VcfCfAdapter<SynologyConfig>
─────────────────────────────────────────────────────────────────────
Layer 2: vcfcf-adapter-base.jar (THIS PROJECT'S FRAMEWORK, v2)
         abstract class VcfCfAdapter<C> extends AdapterBase
─────────────────────────────────────────────────────────────────────
Layer 1: vrops-adapters-sdk.jar (Broadcom, on appliance classpath)
         AdapterBase / AdapterInterface3
```

**v2 change (2026-06-09):** Layer 2 previously extended
`UnlicensedAdapter` from `aria-ops-core.jar` (a BlueMedora/TVS
partner-channel artifact). The framework now extends `AdapterBase`
**directly**, eliminating every `com.vmware.tvs.*` dependency.
`aria-ops-core` is no longer required at compile time or at runtime.
The orchestration (onCollect/onTest/onDiscover/onConfigure/stop hooks)
is implemented from the clean-room behavioral contract in spec/19.

**Rule:** never patch Layer 1 or Layer 2 platform jars. All VCF-CF code
lives at Layer 2 (framework) or Layer 3 (per-adapter).

## Repo layout

```
content/sdk-adapters/<name>/        # Layer 3: Tier 2 adapter projects
    adapter.yaml                    # name, version, adapter_kind, tier:2, deps
    src/com/vcfcf/adapters/<name>/  # Java source (Claude-generated)
    describe.xml                    # hand-authored, or via framework DSL
    resources/resources.properties
    lib/                            # optional: vendor JARs (JDBC driver, etc.)
    docs/                           # docset; see "Generated docset" below

src/vcfcf_managementpacks/
    adapter_framework/src/          # Layer 2 framework Java source
    adapter_runtime/                # pre-compiled JARs:
        vcfcf-adapter-base.jar      #   - Layer 2 (we build, commit, ship)
        vrops-adapters-sdk-*.jar    #   - Layer 1 (Broadcom, frozen)
        aria-ops-core-*.jar         #   - KEPT for reference / v1 compile tests
                                    #     NOT required for v2 framework build
        alive_common.jar            #   - not needed by v2 framework
        alive_platform.jar          #   - not needed by v2 framework
        mpb_adapter3.jar            #   - Tier 1 runtime (unrelated)
    sdk_builder.py                  # javac/jar invocation, pak assembly
    sdk_project.py                  # adapter.yaml loader, project model
```

The Tier 1 directories (`content/managementpacks/`, MPB JAR) are
unchanged. Tier 1 and Tier 2 coexist.

### Generated docset (`docs/`)

`build-sdk` (and the standalone `docs-gen`) runs `docs_gen.py`, which
owns three classes of file under an adapter's `docs/`:

- **Regenerated every build** (hand edits are lost): `README.md` (the
  index), `inventory-tree.md`, `inventory-tree.svg`,
  `inventory-tree.excalidraw`.
- **Scaffolded once, then hand-curated:** `overview.md`, `installing.md`.
- **Read, never written:** `_index_extra.md`. Optional. Its Markdown is
  merged as written (leading and trailing blank lines dropped,
  indentation kept, a UTF-8 BOM ignored) into `README.md` under the heading
  `## Adapter-Specific Documentation`, after Quick Reference. Use it to
  link hand-written pages (for example `data-reference.md`) from the
  index. Write `###` or deeper headings inside it so they nest under the
  merged heading. A missing or blank file adds nothing (#171).

Any other file under `docs/` is the adapter's own and is never touched.

**Push targets (`stitch_targets`, #310).** A pak that pushes keys onto
another adapter's objects through the Suite API (vsanperf onto VMWARE
HostSystem and ClusterComputeResource, compliance onto six VMWARE kinds)
declares them in `adapter.yaml`, since `describe.xml` cannot declare keys
on another adapter's kinds:

```yaml
stitch_targets:
  - adapter_kind: VMWARE                      # required; not the pak's own kind
    resource_kind: HostSystem                 # required; one entry per kind pair
    identity: "VMEntityObjectID + VMEntityVCID"   # required, plain text
    instanced_by: "<vmnic> = vSAN physical NIC"   # optional, plain text
    key_groups:                               # required, non-empty, no duplicates
      - "vSAN Perf|DOM Owner|*"
      - "vSAN Perf|pNIC:<vmnic>|*"
```

`adapter_kind` and `resource_kind` may contain interior spaces (VMWARE's
`VMwareAdapter Instance`) but not `<`, `>`, `|`, a backtick or a control
character. `identity` and `instanced_by` are plain text: markdown
metacharacters in them are escaped, not rendered. `validate-sdk` and
docs-gen reject a malformed stanza with the same message. docs-gen renders
a `## Metrics Pushed Onto` section (one `### Kind (ADAPTER)` heading per
target with its key-group table) in `README.md`, with a quick-reference
line, in `inventory-tree.md`, and in the `overview.md` scaffold (only when
the scaffold is first written). The SVG and Excalidraw diagrams draw the
adapter instance with a dashed "pushes keys" edge to one dashed external
node per target. The stanza is documentation only; a pak without it gets
byte-identical docs.

The inventory tree reads the first `TraversalSpecKind` in `describe.xml`.
Each `ResourcePath` segment may end in the vendor path modifiers
(`knowledge/context/cleanroom-spec/spec/07-relationships-cross-mp.md`):
`/recursive` means the level repeats, so the generator adds a self-edge
(the kind lists itself in Parent(s), the tree shows one
`*(recursive: nests under itself)*` line under it, and the SVG and
Excalidraw draw a loop over the node's top-right corner). `/preferred`
and `/skip` have no confirmed runtime meaning (PR #290: the SDK validator
only constrains where they may appear); the docs give them no topology
and strip them. An edge modifier `::~child` inverts
the segment's edge: that kind is the parent of the previous level, so
Synology's `VMWARE::Datastore::~child` after the iSCSI LUN makes the
Datastore the LUN's parent, as the Cross-MP table says.

A level of another adapter kind is its own node, keyed `ADAPTER::Kind`
and labelled `Kind (ADAPTER)` (Synology: `Datastore (VMWARE)`), so it never
merges with a pak kind of the same name. A `*` level is a wildcard: one
pseudo-kind node per adapter kind, labelled `Any resource kind` (plus
`(ADAPTER)` when foreign), shown in the tree and Parent(s) but not drawn
in the diagram.

Top-level tree nodes come out in a fixed order: the pak's own root kinds
first, in `describe.xml` order, then the other roots (a foreign
`::~child` parent, a wildcard level) sorted by label, then key. Diagram
rows come from the pak's own roots; a foreign parent never pulls the
pak's kinds up a row, and foreign kinds are not drawn in the diagram. The
generator never iterates a set to order output, so two runs give
byte-identical files. Cycles terminate. A cycle no root reaches (for
example `A > B > A` with nothing above it) raises a Python warning naming
the kinds and is drawn from its first edge parent, so the tree is never
silently empty.

A kind with several parents is drawn in full under the first parent met
in `describe.xml` order, and as a one-line `*(see above)*` reference under
each other parent, so every parent > child pair shows in the tree (UniFi
Site > Switch, Synology Storage Pool > Disk).

The diagram puts each kind in its shallowest row, so a parent can share
its child's row (UniFi Gateway > Switch) or sit below it (Synology SSD
Cache > Disk). Those edges are routed through lanes between rows: a
same-row edge leaves the parent's bottom, runs under the row and enters
the child's bottom; an upward edge leaves the parent's top, runs in the
gap above the parent's row and enters the child's bottom. Each lane widens
its gap, so a pak with such edges gets a taller diagram, and the canvas
grows to hold lanes under the last row. Lanes may cross other edges'
connectors without a hop (Synology's SSD Cache > Disk lane crosses the
Volume children's connector), and an upward edge that climbs more than
one row can also cross the rows in between; no pak has one today. In the
Excalidraw, multi-point arrows (lanes and self-loops) are square-cornered
(`roundness: null`), like the SVG.

### Bundled content naming (`content_naming`)

`adapter.yaml` may declare `content_naming`, the naming contract for every
name under `bundled_content` (views, dashboards, super metrics, symptoms,
alerts, reports, recommendations) (#229):

| Value | Meaning |
|---|---|
| `factory_prefixed` (default) | Every name starts with `[VCF CF] ` (RULE-006). |
| `unprefixed` | No name carries `[VCF CF]` or the retired `[VCF Content Factory]`. For a pak that keeps its upstream names (the vCommunity paks). |

Content authors read the field to choose the name form. `validate-sdk` and
`build-sdk` enforce it: a declared contract fails on any mismatch; an
undeclared one applies the default as a single warning, so a pak that
predates the field keeps building until it declares. Any other value is an
`adapter.yaml` schema error. Since kit 1.0.29 (the 2026-11-12 prefix move)
a `factory_prefixed` name in the retired `[VCF Content Factory] ` spelling
is an error whether or not the key is declared, pointing at
`python3 -m vcfcf_common migrate-prefix <pak dir>`
(`authoring/prefix_migration.md`).

### Pak vendor, contact and EULA (`vendor`, `vendor_contact`, `eula_file`)

Optional `adapter.yaml` keys (#336) for a pak the factory did not write:

| Key | Sinks | Absent |
|---|---|---|
| `vendor` | outer and `adapters.zip` `manifest.txt` `"vendor"` (JSON), outer `resources/resources.properties` `VENDOR=` (raw UTF-8 since buildkit 1.0.28; `\uXXXX` for non-ASCII in 1.0.26 and 1.0.27), both `overview.packed` pages `<p>Vendor: ...</p>` (HTML-escaped, non-ASCII as `&#N;`) | `VCF Content Factory` |
| `vendor_contact` | both overview pages, `<p>Contact: ...</p>` under the vendor line; free text (email or URL), not a link | no line |
| `eula_file` | `eula.txt` in the outer pak and in `adapters.zip`: the bytes read once at load (`SdkProjectDef.eula_bytes`), verbatim except that a leading UTF-8 BOM is dropped (the factory `LICENSE` and 57 of 58 reference vendor `eula.txt` files have none); the file is not re-read at assembly, so a later change cannot alter the pak | factory `LICENSE` (`_read_license()`; the kit reads its own copy) |

On the overview pages every `adapter.yaml` string is escaped the same way
(`sdk_builder._html_text`): `name` in `<title>` and `<h1>` and the stripped
`description` in `<p>` too, since buildkit 1.0.27 (#338); a multi-line
description keeps its line breaks. `manifest.txt` (JSON) and
`resources.properties` take no HTML escaping.

`name` and `description` (required and optional; any pak) get the same
rejected-character rule as `vendor` since buildkit 1.0.27 (#338, applied by
`sdk_project._reject_bad_chars`, the check `vendor` uses): `name` is
stripped at load, must be non-blank and one line (`_ONE_LINE_BAD_CHARS`, so
a newline or tab is rejected); `description` is stripped and may span lines
(`_MULTI_LINE_BAD_CHARS`: line feed, CRLF and tab allowed, a lone CR
rejected, every other `_ONE_LINE_BAD_CHARS` character rejected). Without
the rule a C1 control decoded as a different character on the page
(`&#133;` reads as an ellipsis, `&#128;` as a euro sign) and a lone
surrogate passed `validate-sdk` and crashed `build-sdk` writing
`resources.properties`. The stripped value is what every sink stamps.

With `eula_file` set, the factory `LICENSE` text also ships as
`<adapter_kind>/lib/vcfcf-adapter-base-LICENSE.txt`, beside the jar it covers.
The buildkit and the bundled `vcfcf-adapter-base.jar` stay MIT whatever
licence the pak itself carries, and MIT requires its notice to travel with
the jar; the jar and its manifest (`Implementation-Vendor: VCF Content
Factory`) are untouched. A non-jar file in `lib/` is safe: first-party
`ServiceDiscoveryAdapter3` ships `lib/sblim-cim-client2.properties` and
`lib/solution_icon.png`, the TVS `TVSManager-2.0.0.pak` ships dozens, a
JDK `URLClassLoader` given the `.txt` alongside the jars still resolves the
jar's classes, and pak-compare rates an extra `adapters.zip` member INFO
(`A1`), as it does a differing manifest `vendor` (`M7`).

`vendor` and `vendor_contact`, when present, must be non-blank one-line
strings (a bare `vendor:` is null and rejected as blank). Rejected
characters (`sdk_project._ONE_LINE_BAD_CHARS`, the error names the code
point and position): C0 controls and DEL, C1 controls U+0080-U+009F, the
line and paragraph separators U+2028/U+2029, the bidi controls U+061C,
U+200E, U+200F, U+202A-U+202E and U+2066-U+2069 (they can make a vendor
display other than it reads), and unpaired surrogates U+D800-U+DFFF. PyYAML
does not pair `"🚀"` escapes, so an emoji must be written raw.
Every other code point encodes in all three sinks (a test runs all of them
through each). `eula_file` must be a non-blank string naming a regular file
inside the project (resolved with symlinks followed; `..` or an absolute
path outside is rejected), readable, UTF-8, without NUL, and with at least
one printable non-space character after a leading BOM (a BOM-only file is
empty). When `eula_file` is set and the factory `LICENSE` is missing,
build-sdk fails rather than ship an empty notice, and `assemble_buildkit`
fails without `LICENSE` instead of writing a placeholder. `validate-sdk` and `build-sdk` (through `load_sdk_project`) fail on
each with the key named. Unknown top-level keys stay ignored. `build-sdk`
prints `vendor:` and `eula:` lines under `assembling adapters.zip`; the default
vendor line says how to set one. They are informational, not warnings. With
none of the keys every pak member is byte-identical to before (verified on
unifi: 210 members, same order, same bytes).

### Who reads the pak-root `resources.properties` (2026-11-11, buildkit 1.0.28)

The outer pak's `resources/resources.properties` (`DISPLAY_NAME`,
`DESCRIPTION`, `VENDOR`) is read by the platform's pak manager, Python, not
Java. `vcopsPakManager.py` (`setupResourceBundle`) opens
`<pak repo>/resources/` through `vc_ops_resource_bundle.ResourceBundle`,
whose `NoSectionConfigParser.read` does
`rp.read().decode('utf-8-sig', errors='ignore')` and feeds the text, under a
dummy `[no-section]` header, to `configparser.ConfigParser`. `LoadManifest`
then passes the manifest's `description`, `display_name` and `vendor` values
through `updateLocalizationValue`: each manifest value is a *key* looked up
in that file, and the manifest value itself is used when the key is absent.
Read in the 9.1.1.0100 appliance OVA's `vmware-vcopssuite-utilities` RPM and
on all three lab appliances over SSH (read only): `vc_ops_resource_bundle.py`
is byte-identical on devel (9.0.2.0200), devel_8_18 and devel_9_1 (sha256
`44acc808aec7...`). The 53 vendor and third-party paks on this workstation
that carry the file (the TVS family, ISV paks, three MPB-built paks) hold
only ASCII in it, no non-ASCII byte and no `\u` escape, and 50 of them put
the key names in `manifest.txt` (`"display_name": "DISPLAY_NAME"` and so
on; the MPB ones only for name and vendor), so they rely on this lookup.
MPB writes the file as raw text with Kotlin `writeText` (UTF-8,
`PakResourcesProperties`). Nothing contradicts the UTF-8 reading.

Consequences:

- Raw UTF-8 is right; `configparser` knows no `\uXXXX` escape, so a
  `é` would show as those six characters. Since 1.0.28 `VENDOR=` is
  written like `DISPLAY_NAME=` and `DESCRIPTION=` (raw UTF-8, backslash and
  line breaks escaped); 1.0.26 and 1.0.27 wrote it as `\uXXXX`.
- The values are effectively unread for our paks: our `manifest.txt` holds
  the literal name, description and vendor, not the key names
  (`DISPLAY_NAME` and so on, as MPB and the iSDK template do), so the
  lookup misses and the manifest value is shown. `configparser` lowercases
  keys, so a manifest value that lowercases to `display_name`,
  `description`, `vendor` or `version` would hit.
- Known, unchanged: the backslash doubling and the `\n` for a line break in
  a description reach a `configparser` reader unconverted, and its default
  interpolation would make a `%` in a value that is looked up fail the
  lookup (the pak manager then uses the manifest value). Neither matters
  while the lookup misses.

The other properties files the builder writes have Java readers and keep
their encodings: `<adapter_kind>/conf/logging.properties` (the SDK factory,
`Properties.load`, ISO-8859-1: non-ASCII as `\uXXXX`, #313),
`adapter.properties` (ASCII class and kind names), and the content
localization files under `content/` and `<adapter_kind>/conf/resources/`
(copied from the project, or generated from YAML names, as before).

### Bundled symptoms and alerts vs describe.xml (`content_foreign_adapter_kinds`)

`validate-sdk` and `build-sdk` run the same check on `bundled_content`
symptoms and alerts (`check_bundled_content` in `sdk_builder.py`). Every
alert reference must be bundled. A symptom or alert on the pak's own adapter
kind must name a ResourceKind in `describe.xml`; a symptom's condition key
must be declared on that kind (or sit in a platform group: `badge`,
`System Attributes`, `Super Metric`, `OnlineCapacityAnalytics`,
`System Properties`), with `metric_*` on a metric and `property` on an
`isProperty="true"` attribute; a `defined_on: SELF` set's symptoms must be
on the alert's kind.

Content on **another adapter's kind** (an alert on a built-in vSphere
metric, or on vSphere objects the pak stitches metrics onto) must be named
by the pak, or it fails as a probable typo. Name it with the explicit
opt-in:

```yaml
content_foreign_adapter_kinds: [VMWARE]
```

(a list of adapter kind keys, no duplicates, not the pak's own kind). A kind
`describe.xml` already names (an `adapterKind` attribute, or `adapterkind=`
in a ComputedMetric expression) or a `cross_mp_edges` `foreign_adapter_kind`
counts too, but do not add a `cross_mp_edges` entry just for this: that
stanza is rendered into the pak's docs as a relationship. Keys on a foreign
kind are not checked; that adapter's describe is not in the pak.

## Build approach: Python + `javac`, no Maven

- The only external dependency Tier 2 adds is a **JDK on PATH**
  (`javac`, `jar`). Tier 1 stays zero-dependency.
- Python tooling owns build orchestration: detect JDK, build
  classpath, invoke `javac`, package adapter JAR, assemble pak.
- No `pom.xml`, no Gradle wrapper. Compile classpath is
  `vcfcf-adapter-base.jar` + the 9.0.2 SDK jar (`vrops-adapters-sdk-9.0.2.0.25137845.jar`; see "SDK jar by platform version") + `aria-ops-core-*.jar`
  (kept for v1 adapter compilation until all v1 adapters migrate) + any
  per-project `lib/*.jar`. Only `vcfcf-adapter-base.jar` and conditionally
  `aria-ops-core` (v1 only) are bundled into the pak's `lib/`;
  `vrops-adapters-sdk` is never bundled (resolves from appliance classpath).
- The framework JAR (`vcfcf-adapter-base.jar`) is built **once by us**
  and committed; users never compile it.
- Build command: `python3 -m vcfcf_managementpacks build-sdk <project-dir>`.
- Auto-detect: bare `build <arg>` routes to Tier 1 if `arg` ends in
  `.yaml`, Tier 2 if it's a directory with `adapter.yaml`.

## Framework scope (v2)

All components compile against the 9.0.2 SDK jar
(`vrops-adapters-sdk-9.0.2.0.25137845.jar`, or the 9.0.2.0200 rebuild) only.

| Component | Package | What it does |
|---|---|---|
| `VcfCfAdapter<C>` | `com.vcfcf.adapter` | Abstract base. Extends AdapterBase directly. Typed config binding, full lifecycle orchestration (onCollect/onTest/onDiscover/onConfigure), MetricDataCache, cancellation, platform SSL. |
| `VcfCfTester<C>` | `com.vcfcf.adapter.spi` | SPI: adapter-supplied connectivity test. Throws on failure; message is surfaced via TestParam (§5). |
| `VcfCfDiscoverer<C>` | `com.vcfcf.adapter.spi` | SPI: adapter-supplied resource enumeration. Populates DiscoveryResult directly (§6). |
| `VcfCfCollector<C>` | `com.vcfcf.adapter.spi` | SPI: adapter-supplied per-resource data gather. Provides collect/collectEvents/collectRelationships/rediscover/mapCollectException. |
| `HttpClientBuilder` | `com.vcfcf.adapter.http` | Fluent builder over stdlib HTTP client. Default: JVM trust store. `platformSsl(this)` for platform trust; `platformSsl(this, dialledHost)` adds the opt-in certificate name check (1.0.17, #185); `allowInsecure(true)` as explicit lab opt-out. `timeout(Duration)` is the per-request budget from send to response headers (default 30 s); `connectTimeout(Duration)` bounds establishing the connection and defaults to `timeout` (1.0.17, #222; a zero or negative value is rejected in the setter, `null` falls back), so a short connect timeout makes an unreachable target fail fast while a slow call keeps the full read budget. |
| `CertificateNames` | `com.vcfcf.adapter.http` | Opt-in certificate name checking (1.0.17, #185, #206): `nameCheckingContext`, `strictHostnameVerifier`, `secure(HttpsURLConnection, factory)`, `isNameMismatch`, `isNoUsableHost`, `mismatchedHost`. See "Accepting an untrusted target certificate". No SDK dependency. |
| `ManagedHttpClient` | `com.vcfcf.adapter.http` | HTTP wrapper with base URL, auth, retry, DNS round-robin. |
| `AuthStrategy` + `BasicAuth`, `BearerAuth`, `SessionCookieAuth` | `com.vcfcf.adapter.auth` | Auth plug-in SPI and implementations. |
| `RetryPolicy` | `com.vcfcf.adapter.retry` | Exponential backoff + jitter. Default 3 attempts, 500ms base, 200ms jitter. |
| `RelationshipBuilder` | `com.vcfcf.adapter.stitch` | Fluent builder producing a `Relationships` object. Full-set semantics (`setRelationships`) by default; delta via `buildDelta()`. No aria-ops-core dependency. |
| `ForeignResourceResolver` | `com.vcfcf.adapter.stitch` | Cross-MP resource lookup through a `SuiteApiBridge` functional interface. No TVS/aria-ops-core compile dependency. Optional — only for adapters that do cross-MP stitching. |
| `MetricPusher` | `com.vcfcf.adapter.metric` | Fluent helper for pushing metrics and properties. Uses `new MetricKey(true, key)` for properties (bug fix vs v1). |
| `DescribeBuilder` | `com.vcfcf.adapter.describe` | describe.xml XML generator. No SDK dependency. |
| `SimpleJson` | `com.vcfcf.adapter.json` | Zero-dep recursive-descent JSON parser. |
| `AmbientCredential` | `com.vcfcf.adapter.stitch` | Reads `/usr/lib/vmware-vcops/user/conf/maintenanceuser.properties`; decrypts via SDK `Crypt.getDefaultCrypt().decrypt()` — the only FIPS-safe path under `-Dorg.bouncycastle.fips.approved_only=true` (9.1+). Path resolution order: (1) system property `vcfcf.suiteapi.credential.path` if set; (2) hard-wired default `/usr/lib/vmware-vcops/user/conf/maintenanceuser.properties`. **`CommonConstants.VCOPS` is NOT used** — it is a product display-name string (`"VCF Ops"`), not a filesystem path. See `knowledge/lessons/sdk-constants-are-display-names.md`. Never hand-roll the cipher. |
| `SuiteApiStitchClient` | `com.vcfcf.adapter.stitch` | Framework REST transport for Suite API stitching. Token cached per instance; re-acquired on 401; released on `close()` / `discard()`, after which the client refuses every call. Credential resolution: explicit adapter-config fields > ambient `maintenanceuser.properties` > fail with actionable message. **Unified transport:** ALL calls go through `VcfCfAdapter.openPlatformConnection` (`HttpsURLConnection` mirroring the vendor `SuiteAPIClient`: trust-all + ignore-hostname, or cluster truststore + ignore-hostname when `IS_FIPS=true`; see "SSL / hostname verification" below). No `java.net.http.HttpClient` path. source-11 baseline. |
| `SuiteApiStitcher` | `com.vcfcf.adapter.stitch` | Thin facade adapter authors hold as a field. Factory methods: `SuiteApiStitcher.create(adapter, logger)` (ambient) and `SuiteApiStitcher.createExplicit(adapter, logger, host, user, pass)` (remote-collector fallback). No transport code required in the adapter. Surface: `pushProperties`, `pushStats`, the batch pushes (`pushPropertiesBatch`, `pushStatsBatch`, `pushBatch`), the typed batch pushes (`pushTypedPropertiesBatch`, `pushTypedBatch`: property values `String` or `Number`), `pushEvents`, `addChild` / `addChildren` (additive Suite API relationship POST, never PUT), `findSingletonResourceId`, `get` (and `get(path, accept)`), `post(path, jsonBody[, maxResponseBytes])` (read-style query endpoints only, response capped at 8 MiB by default), `discard` / `close` / `isClosed`. A non-2xx `get` or `post` throws `SuiteApiHttpException` (status, `apiErrorCode`, body excerpt); the pushes never throw. Contract for the post, events and numeric-property additions: "Stitcher reads, events and numeric properties" below. |
| `SuiteApiEvent` | `com.vcfcf.adapter.stitch` | Immutable event for `pushEvents` (type, resource UUID, message, start time; optional severity, DIAGNOSTIC subtype, `managedExternally`, cancel time). `NOTIFICATION` is refused by `pushEvents`. |

## Pak format — hard-won lessons (2026-05-19)

These were discovered empirically by installing SDK paks on VCF Ops
9.0.2 and diagnosing failures via appliance logs.

| Aspect | Requirement | What happens if wrong |
|---|---|---|
| `manifest.txt` (outer + inner) | JSON format, both identical | Staging hangs or install fails silently |
| `manifest.txt` `adapters:` field | `["adapters.zip"]` — **required** | STAGE phase can't locate the adapter archive; install hangs |
| `manifest.txt` `pak_icon:` | `"default.svg"` — must be a valid SVG, not 0-byte | Validate phase rejects: "incorrect format--exiting" |
| Inner `adapters.zip` | Must duplicate `manifest.txt`, `eula.txt`, `default.svg` from outer pak | Validate phase rejects missing files |
| `eula.txt` | Non-empty (MIT license text) | UI shows blank EULA page |
| ZIP directory entries | Explicit zero-byte directory entries required for every subdirectory in `adapters.zip` | `SyncAdapters.extractFiles()` throws `NoSuchFileException` — parent dirs don't exist |
| `vrops-adapters-sdk.jar` | **Do NOT bundle in `<adapter>/lib/`** — resolves from the appliance shared classpath at runtime. Keep on `javac` compile classpath only. Historical note: this row previously stated "must bundle" citing a 14ms `installSolution` failure. That failure was **misattributed** — it was the missing-directory-entries structural bug of the same era (a true classpath problem surfaces as `NoClassDefFoundError` during collection, not a 14ms install rejection). Disproven by C2 install test: build 42, devel + prod, 2026-06-09 — install succeeded, full collection cycle ran, zero classloading errors in adapter logs. See `knowledge/context/investigations/c2_no_sdk_jar_install_test.md`. | No failure — the appliance ships the SDK jar on its own classpath; the adapter resolves it cleanly at runtime. |
| `aria-ops-core.jar` | **v1 adapters: must bundle in `<adapter>/lib/`** — not on the appliance shared classpath. **v2 adapters: do NOT bundle** — framework v2 eliminated all `com.vmware.tvs.*` dependencies. Auto-detected at build time by scanning compiled class bytecode for `com/vmware/tvs` references (`sdk_builder._needs_aria_ops_core()`). This row becomes fully obsolete once all adapters (synology, unifi, compliance as of 2026-06-09) are migrated to framework v2. | v1: runtime `NoClassDefFoundError` for `com.vmware.tvs.*` types. v2: no impact — no TVS types referenced. |
| Adapter JAR | `<adapter_kind>.jar` at root of `adapters.zip`, contains `adapter.properties` (ENTRYCLASS + KINDKEY) | Adapter kind not registered |
| Icons | SVG format at `conf/images/{AdapterKind,ResourceKind,TraversalSpec}/` | Generic icons in UI |
| Build number | Must increment on each rebuild — same version = platform skips JAR replacement | "Folder digests are not different" — old buggy JARs persist |

### Pak structure (canonical, v2)

```
vcfcf_<adapter_kind>.<version>.<build>.pak        [outer ZIP]
  manifest.txt                                     [JSON]
  eula.txt                                         [MIT license, or adapter.yaml eula_file]
  default.svg                                      [AdapterKind icon]
  resources/resources.properties                   [empty or i18n]
  adapters.zip                                     [inner ZIP]
    manifest.txt                                   [JSON — same as outer]
    eula.txt                                       [same as outer]
    default.svg                                    [same as outer]
    resources/                                     [dir entry]
    resources/resources.properties
    <adapter_kind>.jar                             [entry JAR]
      adapter.properties                           [ENTRYCLASS + KINDKEY]
      com/vcfcf/adapters/<name>/*.class
    <adapter_kind>/                                [dir entry]
    <adapter_kind>/conf/                           [dir entry]
    <adapter_kind>/conf/describe.xml
    <adapter_kind>/conf/resources/                 [dir entry]
    <adapter_kind>/conf/resources/resources.properties
    <adapter_kind>/conf/images/                    [dir entry]
    <adapter_kind>/conf/images/AdapterKind/        [dir entry]
    <adapter_kind>/conf/images/AdapterKind/<ak>.svg
    <adapter_kind>/conf/images/ResourceKind/       [dir entry]
    <adapter_kind>/conf/images/ResourceKind/<rk>.svg  [one per ResourceKind]
    <adapter_kind>/conf/images/TraversalSpec/      [dir entry]
    <adapter_kind>/conf/images/TraversalSpec/default.svg
    <adapter_kind>/lib/                            [dir entry]
    <adapter_kind>/lib/vcfcf-adapter-base.jar
    <adapter_kind>/lib/vcfcf-adapter-base-LICENSE.txt [only with adapter.yaml eula_file, #336]
    <adapter_kind>/lib/aria-ops-core-*.jar         [v1 adapters only — omitted for v2]
    <adapter_kind>/lib/[project vendor JARs]
    # vrops-adapters-sdk-*.jar is NOT bundled — resolves from appliance classpath
    <adapter_kind>/work/                           [dir entry]
    <adapter_kind>/doc/                            [dir entry]
```

**C2 shape (2026-06-09 onwards):** `vrops-adapters-sdk-*.jar` is no longer bundled
— it resolves from the appliance shared classpath at runtime (proven by C2 test,
see `knowledge/context/investigations/c2_no_sdk_jar_install_test.md`).
`aria-ops-core-*.jar` is bundled only for v1 adapters (detected automatically by
scanning compiled class bytecode for `com/vmware/tvs` references). v2 adapters
get neither. `vcfcf-adapter-base.jar` + optional project vendor JARs are always
bundled.

### Tier 1 vs Tier 2 comparison

| | Tier 1 (MPB) | Tier 2 (SDK) |
|---|---|---|
| `template.json` | Yes (BuilderFile) | No |
| `design.json` | Yes | No |
| Adapter JAR | `mpb_adapter-*.jar` (Broadcom) | `<name>.jar` (we built) |
| `describe.xml` | Generated by MPB | Hand-authored |
| Icons | SVG | SVG |
| Outer pak prefix | `mpb_vcf_content_factory_*` | `vcfcf_*` |

## Verification

After every build, run `pak-compare` against an SDK reference pak (e.g.
HPE SimpliVity, Pure Storage). Zero BLOCKINGs is the install gate, same
as Tier 1.

The gate is enforced by exit code (#181), in both the factory CLI and the
buildkit (`python3 -m sdk_buildkit`), from buildkit 1.0.11:

- One reference rule everywhere: the gate is judged against the CLOSEST
  reference pak (fewest BLOCKING, then WARNING, then INFO). In
  `--reference-dir` mode every pak in the directory is compared and
  reported, but an unrelated reference (an MPB pak beside SDK paks) cannot
  fail the build.
- `pak-compare` exits 1 when the closest reference reports any BLOCKING
  finding, or when the comparison cannot run; 0 only on a clean run. CI
  gates on the exit code, not on grepping the report.
- `build-sdk` compares against every pak in its reference directory after
  assembling the pak and fails the build on a BLOCKING against the closest
  one, or on a crashed compare. With `--release` it also
  fails when no reference pak is available, and deletes the failed pak so
  no later step can publish it.
- `build-sdk --pak-compare-warn-only` downgrades the gate to warnings for a
  dev build only; it is refused together with `--release`.
- A factory checkout has no reference pak unless one is placed under
  `tmp/reference_paks/`; a dev build there logs the skip. The buildkit
  always bundles one under `sdk_buildkit/reference_paks/`.
- `javac` runs with `-proc:none` (framework and adapter compiles), so an
  annotation processor inside a classpath jar never executes at build time.

### Stock content id guard (#345, buildkit 1.0.29)

`validate-sdk` and `build-sdk` refuse a pak whose bundled content defines a
view, dashboard, report template, super metric, symptom, alert or
recommendation under an id VCF Operations ships as its own: installing it
would overwrite the stock object and uninstalling it would delete it (the
retired vCommunity port deleted 64 stock views that way). An error, not a
warning, in both the factory and the kit: before the compile against the
bundled content (naming the YAML), and again on the built pak (a
`--release` build deletes a failing pak, as the pak-compare gate does).
References to stock ids (a widget pointing at a stock view) are fine. The
baseline ships in the kit as `sdk_buildkit/stock_ids_baseline.json`; without
it, or when a member of the built pak cannot be read, every build fails.
The baseline holds no super metric or recommendation ids, so those types
are scanned but not checked, and the pass line says so. The escape hatch is adapter.yaml `stock_id_allowlist`
(`type`, `id`, `reason` per entry; a warning on every build). Read-only
check of any pak: `python3 -m sdk_buildkit stock-id-check <pak>`. Full
reference: `stock_id_guard.md`.

### Pak content gate and content layout (2026-11-14, buildkit 1.0.29)

The pak installer reports success whatever its content import did, so
`build-sdk` reads the pak's `content/` tree back before it ships
(`vcfcf_core/packaging/pak_content.py`, `PakContentGateError`; a release
build deletes a failing pak) and `validate-sdk` runs the same gate on a
content-only render, no compile. It refuses:

- a localization entry with an empty value, a key over 64 characters, a
  line that is not `view.<id>.<key>` for a ViewDef in the same
  `content/reports/<dir>/`, a ViewDef `localizationKey` with no entry, and
  an empty value in a dashboard's `resources/*.properties` (the content
  schema gives the value `minLength 1`; one bad line fails the whole
  directory, a report and every view it embeds);
- any content id defined more than once across the pak's files, naming
  every location. This is factory policy (the vendor shape; which of two
  differing copies the importer keeps is not specified), not a measured
  import failure: on 9.0.2 a symptom defined twice updates in place (probe
  T2, `investigations/2026-11-14-symptom-duplicate-key-on-902.md`).
  Identical copies are allowed for a ViewDef embedded in a report's
  directory as well as its own (the importer upserts views; measured) and
  for a recommendation carried in each alert file that names it.
  "Identical" is `pak_content.canonical_definition`: same tag, attributes
  (any order), text and children; not the element's own tail or
  whitespace-only text between children, which depend on its position (the
  renderer indents a last sibling differently). Recommendation copies are
  inferred safe (see below);
- a definition whose id its type's grammar refuses
  (`vcfcf_core/content_ids.py`, `pak_content.id_grammar_errors`): a
  recommendation key starting `Recommendation-` but not `Recommendation-df-`
  or `Recommendation-ud-` (measured: 9.0.2 refuses the whole alert file), a
  `content/alertdefs/` recommendation key that is not an `xs:ID` (the pak
  alert schema's type; so an alert YAML on an adapter kind with a space needs
  an explicit recommendation `id:`), an
  empty symptom or alert id, a view, dashboard, report or super metric id
  that is not a UUID (the form of every one read; not a measured refusal).
  Grammar and evidence: `wire-formats/alert_fidelity_wire_format.md` §Id
  grammar.

Layout this enforces: no localization entry for an empty text; keys and
values escaped for `java.util.Properties` (non-ASCII as `\uXXXX`, so the
file reads the same under a UTF-8 or an ISO-8859-1 reader, and every entry
is read back before the bundle is written); each `content/alertdefs/` file
carries its alerts with every bundled symptom and recommendation they
reference, and `content/symptomdefs/` only the symptoms no bundled alert
references.

Why the alert file carries its symptoms: `installContent` imports
`alertdefs/` before `symptomdefs/`, and an alert whose symptoms do not exist
yet is not created (Synology 0.0.0.35). The vendor paks with content-tree
alerts (Physical SAN, Kubernetes) ship every symptom inside the alert file
and no `symptomdefs/`.

**Grouping and blast radius.** One file is one symptom import batch, and a
batch is all-or-nothing: one bad definition (Synology's DT symptom) or one
purged symptom id (the 9.0.2 mechanism below) fails every symptom in the
file, and the file's alerts install with empty symptom sets. So files stay
small: alerts are grouped only when they share a bundled **symptom** (it can
be defined once and still sit beside each alert that uses it). Alerts that
share only a recommendation keep separate files, each carrying an identical
copy of it. The trade-off: a recommendation defined in several files is not
measured. It is inferred safe because a duplicated symptom updates in place
on 9.0.2, and Synology 0.0.0.35 carried one recommendation in two alert
files on 8.18.7 and 9.1.1 and lost only its DT symptom and that symptom's
alert (whether the recommendation was attached to both alerts was not
recorded). It is the old layout's recommendation handling, unchanged; only
the symptoms moved. Merging would have
put unrelated alerts' symptoms in one batch (unifi's three offline alerts,
synology's Storage Pool and Volume alerts).

**What actually lost the 0.0.0.15 content on 9.0.2:** symptom ids with
history on that instance. A delete (uninstall, an upgrade that drops the
id, a REST delete) is a soft delete; a daily cleaner purges the tombstone
after `CANCELLED_ALERTS_SYMPTOMS_RETENTION_TIME_IN_DAYS` (45 on devel) but
leaves its `SymptomRelationship-` row, and every later create of that id
fails (`duplicate key ... kv_symptomproblemdefinition_pkey`). Same code on
8.18.7 and 9.1.1. Rule: `alert_fidelity_wire_format.md` §Symptom ids are
burned after a delete.

**Upgrading a pak built with the old layout.** Known, 9.0.2 only: pak
content is tracked by id per type from both directories, file names play no
part (installer bytecode: one symptom-id set for `alertdefs/` and
`symptomdefs/`; obsolete = recorded before minus this run), and an
old-to-new upgrade with the same ids updates every symptom and alert in
place and deletes nothing (probe T4b, re-read 10 minutes later). Unknown:
9.1.1 and 8.18.7 (no bytecode read, no probe), real pak scale (synology's
DT group, unifi's recommendation in three files), and whether active alerts
keep their ids and start times. Before synology, unifi or vsanperf are
rebuilt and released, prove live (list endpoints, not GET by id):

1. On 9.1.1 and 8.18.7: upgrade synology and unifi from the shipped build to
   the new layout; before and after, symptom ids, alert symptom sets and
   conditions, recommendations attached to each alert; nothing deleted in
   the minutes after the import.
2. The same upgrade on 9.0.2 at synology scale, DT group included.
3. Uninstall after each upgrade: the alert-file-only symptoms are removed,
   and nothing else.
4. Active alerts survive the upgrade with the same ids and start times.
5. The post-install content check agrees with list-endpoint truth on every
   run above and gives no false alarm on 9.1.1.
6. On 9.0.2, a fresh-id rebuild of vCommunity Java (the purged ids
   re-minted) installs complete; and a view column with no localization
   entry shows the metric's default label in the browser.

`install` then counts the pak's views, report templates, symptoms and
alerts on the instance (`post_install_content.py`, exit 3 on a shortfall,
naming a purged symptom id as the likely cause of a missing symptom or an
emptied alert).

### Defect gate in pak repos (generated vendored copy, #226)

Each pak repo's release CI runs the RULE-012 gate as `ci/defect_gate.py`
(plain script, stdlib only) BEFORE it downloads the buildkit, so it cannot
use `sdk_buildkit/defect_gate.py`. Decision (#226): the factory module
`src/vcfcf_packaging/defects.py` is the single implementation, and
`ci/defect_gate.py` is a GENERATED copy of it, never hand-edited.

- Generate: `python3 -m vcfcf_packaging vendor-defect-gate --out <pak>/ci/defect_gate.py`.
  The output is a `#` comment header carrying
  `vcfcf-defect-gate-source-sha256` (the factory module it came from) and
  `vcfcf-defect-gate-body-sha256` (everything below the header), then the
  module with exactly one line changed: `_STANDALONE_REQUIRE_REGISTRY = True`.
  Deterministic, so a copy is checked by regenerating it.
- Behaviour difference from the factory CLI, by design: the vendored copy
  always applies `--require-registry`. Pak CI fetched the registry on
  purpose, so it exits 1, as the hand-vendored gate did, on:
  - an absent, empty or unrecognised registry (no valid entry);
  - any malformed entry whose target cannot be confirmed (`Affects:` missing,
    misspelled, without the bold, empty, under a malformed heading with
    other bullets, or a multi-token value whose candidates do not include
    the gated pak) and that does not already refuse this pak
    (`unconfirmed_errors()`, #226 review B1).

  The factory's own `defect-gate`, `release`, `publish` and the pre-push
  hook never pass the flag and keep RULE-012's isolation: an absent
  registry and an unconfirmed entry both warn and pass. In every caller a
  malformed entry refuses (exit 2) every pak it names, and an entry
  confirmed to name another pak does not refuse this one.
- Pak CI checks its copy against the factory (#226 review B2, Scott's
  decision 2026-10-26): `python3 ci/defect_gate.py --verify-vendored
  --against <defects.py> --against-ref <sha>`, with `defects.py` fetched AS
  DATA (never executed) at the same factory commit as the registry. Exit 1
  when the copy was edited after generation, carries a byte-order mark, or
  is not what that `defects.py` generates; the stale message names the fix,
  "regenerate with 'python3 -m vcfcf_packaging vendor-defect-gate --out
  ci/defect_gate.py' from a factory checkout at <sha>". Trade accepted: any
  change to `defects.py` on factory `main` blocks every pak's tag build until
  that pak regenerates (one command), so an old parser never gates the
  newest registry. `--verify-vendored` without `--against` only proves no
  hand edit. On the buildkit's copy it exits 1 and says it is the kit copy,
  which carries no checksums.
- Factory-side drift check: `python3 -m vcfcf_packaging vendor-defect-gate --check`
  with no paths checks the live managed paks (read through
  `managed_paks.load_registry()`, so retired paks never appear) plus the
  sdk-template clone, and skips a clone that is not present. Never glob
  `content/sdk-adapters/*`: that matches the retired vcommunity clones.

**Adopting it in a pak repo.** The repos are the live managed paks
(compliance, unifi, synology today; take the list from the registry reader)
plus `vcf-content-factory-sdk-template`. Skip the retired vcommunity,
vcommunity-os and vcommunity-vsphere. Do this only from a factory `main`
that contains the #226 review B1 matrix rows, since deleting the pak-side
test file relies on the factory matrix covering what it covered. In each
repo:

1. `python3 -m vcfcf_packaging vendor-defect-gate --out content/sdk-adapters/<name>/ci/defect_gate.py`
   (from the factory root).
2. Delete `tests/ci/test_defect_gate.py` and the `tests/ci/` directory. Its
   cases run in the factory, and it fails against the generated copy (it
   expects the old in-process `DefectRegistryError` API and exit 1 where
   the gate now exits 2).
3. In `.github/workflows/build-pak-on-tag.yml`, DELETE the
   "Test the vendored defect gate" step
   (`python3 -m unittest discover -s tests/ci ...`). Left in place after
   step 2 it exits 5 ("NO TESTS RAN") and breaks every tag build.
4. Replace the "Defect gate (RULE-012)" step's `run:` from the `REG_SHA=`
   line down with the block below. Two changes from today's step:
   - `REG_SHA` resolves factory `main`'s HEAD commit instead of the last
     commit that touched the registry. The registry content is the same
     (HEAD carries the latest `defects.md`), but `defects.py` must come
     from the SAME commit: at the registry's last-touching commit it can be
     older than the module the pak regenerated from, which would fail a
     fresh copy as stale. The log still names the exact commit that gated
     the release.
   - `defects.py` is fetched with `curl -o` into a file that nothing
     executes or imports; only `--against` reads it, as text, to regenerate
     and compare. The gate code that runs is still the committed
     `ci/defect_gate.py`, so no remote code crosses onto the runner.

   ```yaml
          REG_SHA="$(gh api "repos/${REGISTRY_REPO}/commits/main" --jq '.sha')"
          if ! printf '%s' "$REG_SHA" | grep -qE '^[0-9a-f]{40}$'; then
            echo "::error::Could not resolve ${REGISTRY_REPO} main (got '${REG_SHA}'). Failing closed." >&2
            exit 1
          fi
          RAW="https://raw.githubusercontent.com/${REGISTRY_REPO}/${REG_SHA}"
          # Both DATA, both at one pinned commit: the registry, and the gate
          # module the vendored copy must have been generated from. Neither
          # is executed; defects_src.py is only read by --against.
          curl -fsSL "${RAW}/${REGISTRY_PATH}" -o defects.md
          curl -fsSL "${RAW}/src/vcfcf_packaging/defects.py" -o defects_src.py
          echo "Defect registry and gate source: ${REGISTRY_REPO}@${REG_SHA}"
          python3 ci/defect_gate.py --verify-vendored \
            --against defects_src.py --against-ref "$REG_SHA"
          echo "Gating pak '$NAME' against the live factory defect registry (vendored gate)..."
          python3 ci/defect_gate.py --pak "$NAME" --registry defects.md
          # exit 0 = clear; 1 = stale or edited gate, or an unusable registry
          # (absent, empty, or an entry whose target cannot be read);
          # 2 = refused (an open blocker, or a malformed entry naming this pak).
          # Any non-zero propagates via set -e and fails the build before it starts.
   ```

   Everything above `REG_SHA=` in that step (`set -euo pipefail`, the
   `NAME` derivation, the missing-`ci/defect_gate.py` check) stays.
5. Rewrite the comment block above the gate steps. It still says to
   re-vendor by hand and reconcile the two implementations, that a malformed
   DEF heading exits 1, and the inline exit comment reads "1 = bad
   registry". The new text: the gate is generated by `vendor-defect-gate`
   and never edited; regenerate it when the factory's `defects.py` changes;
   exit 0 clear, 1 unusable registry, an entry whose target cannot be read,
   or a failed verify, 2 refused (an open blocker, or a malformed entry
   naming this pak).
6. From the factory: `python3 -m vcfcf_packaging vendor-defect-gate --check`
   reports OK for every clone.

`tests/test_defect_gate_parity.py` runs one fixture matrix (ported from the
template's `tests/ci/test_defect_gate.py`) against the module, the buildkit
copy and the generated vendored copy. Script mode without the managed-paks
registry is covered by `tests/test_defect_affects_single_token.py`.

## Agent roster for Tier 2

| Agent | Posture | Spawn when |
|---|---|---|
| `sdk-adapter-author` | Author (Java) | After `mp-designer` produces an approved Tier 2 design. Writes Java + describe.xml under `content/sdk-adapters/<name>/`. Validates with `validate-sdk` and builds with `build-sdk`. |
| `sdk-adapter-reviewer` | Read-only review | After `sdk-adapter-author` reports a build, before the install gate. |

There is no separate build agent. `sdk-adapter-author` runs `build-sdk`
(the `vcfcf_managementpacks` CLI) for the local dev preview; the official
pak is built by the adapter repo's own CI on a `v*` tag, with no agent in
the loop.

`mp-designer` is updated (not duplicated) — interview now includes
tier evaluation per `tier_decision_framework.md`.

## Cross-references into the cleanroom spec

The cleanroom bundle under `cleanroom-spec/` is the ground truth for
SDK behavior:

| Question | Read |
|---|---|
| What's the adapter lifecycle / SPI? | `spec/01-adapter-lifecycle.md` |
| What does describe.xml allow? | `spec/02a-describe-xsd-canonical.md` |
| Full behavioral contract (v2 orchestrator target)? | `spec/19-adapterbase-behavioral-contract.md` |
| How does relationships emission work? | `spec/07-relationships-cross-mp.md` |
| Pak layout / classloading? | `spec/13-classloading-and-classpath.md` |
| Install / signing on the appliance? | `spec/16-platform-install-and-signing.md` |
| Why these framework choices? | `spec/17-vcfcf-framework-design-guidance.md` |
| What does an authored Tier 2 adapter look like? | `spec/15-tier2-handoff-for-vcf-cf.md` |

## configure() vs onConfigure() — v2 call chain

In v2, adapter authors implement **`configureAdapter(ResourceStatus,
ResourceConfig)`** instead of v1's `configure(ResourceStatus,
ResourceConfig)`. The orchestration:

1. `AdapterBase.configure(AdapterConfig)` (final — platform calls this)
2. → `VcfCfAdapter.onConfigure(ResourceStatus, ResourceConfig)` (our override)
3. → resets abort flag, closes old HTTP client
4. → `configureAdapter(ResourceStatus, ResourceConfig)` (adapter author's code)
5. → creates new `MetricDataCache` instance

The logger field notes from v1 still apply: use `logInfo()` / `logWarn()`
/ `logError()` helpers on `VcfCfAdapter`. Do NOT use the inherited Log4j
path directly.

## Adapter authoring contract — critical rules (v2)

These requirements are unchanged from v1 except where noted.

### Constructors (both required — UNCHANGED)

```java
public MyAdapter() { super(); }
public MyAdapter(String adapterDir, Integer instanceId) {
    super(adapterDir, instanceId);
}
```

### SPI methods replace v1 abstract methods

v1 required: `configure()`, `getTester()`, `getDiscoverer()`,
`getLiveDataCollector()`, `getHistoricalDataCollector()`,
`getAutoDiscoveryEnabled()`, `needRediscovery()`.

v2 requires: `configureAdapter()`, `getTester()`, `getDiscoverer()`,
`getCollector()` (consolidates live+historical), `onDescribe()`.

See `knowledge/context/framework_v2_migration.md` for the full import/API mapping.

### Per-resource status required every cycle — NEW in v2

The orchestrator calls `setResourceStatus()` automatically based on
whether `collect()` succeeds or throws. For custom status semantics,
override `VcfCfCollector.mapCollectException(Exception)`.

**Adapter instance status (issue #223, buildkit 1.0.14).** SDK 2.2 bytecode
(`AdapterBase.setResourceStatus` / `isValidStatusForResource`): ERROR and DOWN
are accepted only on the adapter instance resource, the account row in
Integrations > Accounts. A child resource accepts only NONE, DATA_RECEIVING
and NO_DATA_RECEIVING; anything else is refused (`setResourceStatus` returns
false and the SDK logs a WARN). The SDK's own helpers for a failed instance
are `setAdapterError(LocalizedMsg)` and `setAdapterDown(...)`. So the
framework now sets the adapter instance at the end of a completed cycle: ERROR
(or DOWN when every failure mapped to DOWN) when every resource the cycle
collected failed with ERROR or DOWN, and ERROR when there was nothing to
collect and the discovery step (`rediscover` or `discoverOnCollect`) failed,
with a one-line reason naming the first failure. That reason, the first
failing resource's exception class and message, is shown on the account row
to any user with Integrations access, so `collect()` must throw messages free
of credentials, session ids and tokens; the framework redacts Bearer / Basic /
OpsToken values, `password=`-style pairs and `user:password@` URL userinfo as a
best-effort backstop only (review W1). A partial failure, a
NO_DATA_RECEIVING mapping, or a cycle cut short by a stop or interrupt (also
an interrupt the collector wrapped, seen through the thread's interrupt flag) sets
nothing, and the next cycle starts from the SDK default again. Before this a
cached login failure left the account showing "Collecting" (UniFi build 14
devel_9_1 proof). Not yet seen on a live account row: what the UI shows for an
instance in ERROR is unproven.

**Failed child objects (issue #245, buildkit 1.0.19).** Until 1.0.19,
`mapCollectException` returning ERROR or DOWN for a child never reached the
platform: `setStatusSafe` checked the adapter-instance list
(`isAdapterAllowedStatus`), the SDK then refused the status on the child (WARN
`Setting status '...' to resource '...' is not allowed.`, `false` returned and
ignored), and the object kept its previous status. The gate is the same on
8.18.7, 9.0 (2.2) and 9.1.1.0100 (javap of `AdapterBase.isValidStatusForResource`
and both `ResourceStatusEnum` lists on all three jars); details in
`cleanroom-spec/spec/19-adapterbase-behavioral-contract.md` §Per-resource
collection status, correction 2026-10-26. The framework now moves every status
onto the list the SDK accepts for that resource before setting it: on a child,
anything off the child list (ERROR, DOWN, UNKNOWN, OLD_DATA_RECEIVING,
NO_PARENT_MONITORING, COLLECTOR_DOWN, or `null`) becomes NO_DATA_RECEIVING; on
the adapter instance, anything off the instance list becomes ERROR. The
instance is recognised by resource id only, as the SDK's
`isAdapterInstResourceConfig` does (a null id is a child). NO_DATA_RECEIVING is
the one failure state a child accepts and is what the SDK's own
`setAdapterError` / `setAdapterDown` give every monitored object. ERROR and
DOWN still count as failures for the adapter-instance rule above, so an
all-failed cycle still raises the account row; a partial failure shows only on
the failed objects, as NO_DATA_RECEIVING. Logging follows the #192 convention
(say a repeated thing once): the ERROR/DOWN move is one INFO line per cycle
with the count and first object; any other refused status is one WARN per
status per adapter instance; a `false` from `setResourceStatus`, for a child or
for the instance, is logged at WARN every time instead of ignored. A failed
collect logs its stack trace at WARN on the first failure of a streak only;
while the object keeps failing, one WARN line per cycle names the message and
streak length and the trace goes to DEBUG; a success, or the object leaving
the collected set of a completed cycle, ends the streak. Chosen over
raising every partial failure on the account row because one failed object out
of many would turn the whole account red while the rest still collect, and the
object that failed would still show nothing. The thrown-interrupt path, which set ERROR on the interrupted child (also
refused), now sets NO_DATA_RECEIVING. Pak impact: none at source level; a
pak's DOWN-versus-ERROR distinction still decides DOWN versus ERROR on the
account row when everything fails.

### Relationship API changed — v2

v1: `resource.addChild()` / `resource.addParent()` (aria-ops-core Resource).
v2: `RelationshipBuilder.build()` returns a `Relationships` object;
pass it to `adapter.addRelationshipsToCurrentCycle(rels)`.

### setRelationships on a foreign resource — per-adapter scoping proven (VCF Ops 9.0.2)

**Proven behavior (devel 9.0.2, synology build 16, 2026-06-10):**
When a non-owning adapter emits `setRelationships(foreignParent, {ownChildren})`
via `RelationshipBuilder.build()`, the platform **scopes the replacement to
the reporting adapter's edges only** — it does NOT clobber the owning
adapter's edges on the same parent.

Evidence: the `vcf-lab-wld01-cl01-iscsi` VMWARE Datastore retained all 22 of
its VMWARE-collected children (HostSystem, VM, Pods, etc.) after the Synology
adapter's build-16 collect pushed a `SynologyIscsiLun` child edge onto it via
`parentForeign(datastoreKey)` + `RelationshipBuilder.build()`. The Datastore
gained the new LUN child edge while the existing VMWARE child set was
undisturbed. This closed synology-build-16 WARNING-1
(`knowledge/context/reviews/synology-build-16.md`).

**Design implication:** adapters that cross-link to foreign resources via
`parentForeign` + full-set `build()` do NOT need a delta/labeled emission
workaround (`addRelationships`, `setGenericRelationships(…, label)`) to
preserve the owning adapter's edges. The full-set form is safe against foreign
parents on this platform version.

**Open residual:** behavior is confirmed on 9.0.2 only. Not yet verified on
9.1. Flag as an acceptance criterion on the first build-16 equivalent install
on 9.1. See `knowledge/lessons/setrelationships-foreign-adapter-scoped.md`.

### Auto-discovery behavior — changed in v2

v1: controlled by `getAutoDiscoveryEnabled()` gate in UnlicensedAdapter.
v2: the orchestrator always calls `collectResult.addNewResource()` when
`VcfCfCollector.needsRediscovery()` returns true and `rediscover()`
registers new resources via `adapter.registerNewResource()`. For new
resources discovered during collect, call `adapter.registerNewResource(key)`
from within `collect()`.

### Cycle start hook (issue #221, buildkit 1.0.17)

`VcfCfAdapter.onCycleStart()` (protected, default no-op) runs once at the
top of every `onCollect`, before `needsRediscovery`, `discoverOnCollect`
discovery and any per-resource `collect`. Use it for per-cycle state: one
snapshot shared by every resource in the cycle, a failed build cached for
the rest of the cycle. Anything it throws (a `LinkageError` included) is
logged at WARN and the cycle continues, except a `VirtualMachineError` or a
thread kill, which end the cycle; an interrupt has its status restored. `VcfCfCollector.needsRediscovery` is still called
exactly once per cycle (pinned by `AdapterInstanceStatusTest`), so paks
that mark the cycle start there (UniFi build 14, Synology build 31) keep
working until they move to the hook.

### Vanished objects: NOT_EXISTING (unifi#20, buildkit 1.0.22)

Evidence: `knowledge/context/sdk/vanished_object_lifecycle.md`. Before
1.0.22 nothing in the framework told the platform an object was gone, so a
removed device stayed `DATA_RECEIVING` with frozen properties forever (the
UniFi camera case), and the deleted-object retention settings never applied
to it.

**Opt-in (framework review B1).** Nothing is counted or marked unless the
pak overrides `kindsReadThisCycle()` to return the kinds its
`enumerateResources` read in full this cycle. The default is `null`, which
marks nothing, so no pak changes behaviour on 1.0.22 until it opts in. That
a kind was delivered is not proof it was read in full. unifi swallows a
per-site `stat/device` failure (`failedSites`) and still delivers the same
kinds from the other sites, and synology skips a share whose NFS probe
failed (`nfsProbeFailed`) while delivering the other exports. The Broadcom
adapters decide completeness themselves in the same way: vSAN treats the
objects of a failed vCenter as present, and NSX skips the step when its
instance is down.

**Mechanism.** Only for `discoverOnCollect()` adapters that opted in.
`onCollect` records the `ResourceKey`s `enumerateResources` delivers. After
a complete cycle it diffs them against `adapterCache.getMonitoringResources()`
plus `getStoppedResources()`, for the declared kinds only, and counts a miss
per absent resource. At `notExistingMissedCycles()` consecutive misses it
calls `changeResourceState(rc, DiscoveryResult.StateChangeEnum.NOTEXIST)`
with the platform's own `ResourceConfig`. The default is 12, from the
`DockerizedAdapterWrapper` / `implicitNotExistingMissedCycles` precedent,
and 0 turns marking off. The threshold counts cycles, not time: an hour at
5 minutes, 12 minutes at 1 minute. Presence is `ResourceKey` equality (adapter
kind, resource kind, uniqueness identifiers), the key the platform's own
cache map uses. Logging is one INFO line per cycle with the count and first
object.

**Guards (a cycle that fails one counts nothing and marks nothing).**
- The enumeration (or `rediscover`) threw.
- The enumeration delivered no resource.
- The cycle was stopped or interrupted.
- Every collected resource failed (the #223 adapter instance rule).
- The platform resource list could not be read.
- A pak hook threw.

A sighting resets the count even on a guarded cycle.

**Never marked.**
- The adapter instance, matched by id, key or kind, against both the
  `onCollect` argument and `getAdapterInstResource()`.
- Kinds in `notExistingExcludedKinds()`: synthetic and aggregate kinds, and
  any kind registered outside `enumerateResources`.
- Kinds not declared read this cycle.
- Resources of another adapter kind.

Kind sets compare ignoring case.

**First opt-in sweeps orphans (review W3).** Every object the platform
still holds under a key no current enumeration produces is counted from the
first opted-in cycle. Examples are synology objects from before build 34's
DiskStation re-key and unifi `<mac>_0` ports from before #23. They are
marked about 12 cycles later and deleted by retention (6 hours on 9.0 devel,
168 hours by default). Correct, but irreversible.

**After the mark.**
- A marked object that `onCollect` is still handed is not collected.
  Setting `DATA_RECEIVING` on it is what kept the removed camera's
  availability at 1.0.
- If the enumeration delivers it again while the platform still lists it,
  it is sent `StateChangeEnum.START`, unless it was known only as a stopped
  resource when marked.
- The SDK's `AdapterCache.processNotExistingResponse` drops a resource when
  the platform echoes a NOTEXIST back (evidence doc §1). After that there is
  no platform `ResourceConfig` to send START with, and the object can return
  only through normal discovery (the enumeration's `addNewResource`). That
  case is logged at INFO.
- **UNVERIFIED:** neither path is established live. A devel check is owed
  before a pak opts in: mark one throwaway object, re-deliver it, and watch
  START and `addNewResource`.

**State is in memory.** Counts and marks belong to the adapter instance
object. A collector restart starts counts at zero, which gives a later mark
and never an early one. A tracked entry, marked or not, is dropped as soon
as the platform no longer lists its resource (review W2), with one INFO line
per cycle for marked ones.

**Empty is not complete (UniFi build 18 review, 2026-10-28).** A pak may
declare a kind read in full only from a read that returned it, or from
positive evidence the kind is empty. An empty list, an empty child table on
a registered device, or an error code inside a 200 response leaves the kind
out; the framework's "delivered nothing" guard does not catch it because the
World object is always delivered. Cost: a kind's last object is never
auto-removed.

### Logging — UPDATED (componentLogger added)

Use `logInfo()` / `logWarn()` / `logError()` helpers on `VcfCfAdapter`
for adapter-level messages. For helper/component classes that accept a
`Logger` parameter, use `componentLogger(HelperClass.class)` — never
shadow the base's private `adapterLogger()`. See §15 in
`knowledge/context/framework_v2_migration.md` for the full rule and migration
steps.

**Level (issue #224, buildkit 1.0.14):** `componentLogger` and the adapter's
own logger raise a logger to INFO only when INFO is not already enabled. A
DEBUG or TRACE level that the operator or the pak's `conf/logging.properties`
set is kept however often the logger is looked up. Before 1.0.14 every
lookup called `setLevel(INFO)`, so a per-call lookup (UniFi build 14's
failure hook) silently discarded DEBUG. Fetching once in `configureAdapter()`
is still the pattern.

**What reaches the per-instance log (bytecode, SDK 2.2; issue #228):** the
SDK's `AdapterLoggerFactoryImpl` names each logger `(<instanceId>) <name>` and
attaches the instance file appender (`<adapter>_<id>.log`) at the level of the
entry governing the *bare* `<name>`: an entry from the adapter's
`<ADAPTER_HOME>/<adapter jar name>/conf/logging.properties` (vendor paks ship
`<package> = INFO` there, for example `com.vmware.adapter3.nsxt=INFO`), else
the collector root (WARN). `Logger.setLevel` changes only the logger's own
level, never that appender filter. So a framework helper named after its own
class (`com.vcfcf.adapter.stitch.SuiteApiStitcher`) sat outside the pak's
package entry and its INFO never reached the instance log, while the pak's
own classes did. Field evidence that fits only this: on the devel_9_1 Cloud
Proxy, Synology build 32's `SynologyApiClient` INFO line
(`com.vcfcf.adapters.synology`) is in `SynologyAdapter_1505.log` while the
`SuiteApiStitchClient` configure lines from the same configure call are in
neither that log nor `collector.log`; UniFi build 15 the same
(`knowledge/context/investigations/2026-10-16-unifi-15-devel-9-1-proof.md`).
Since buildkit 1.0.14 `componentLogger(cls)` keeps `cls`'s name when it is in
the adapter's package (or a subpackage) and otherwise names the logger as a
child of the adapter class, `<adapter class>.<simple name>` (for example
`com.vcfcf.adapters.unifi.UniFiAdapter.SuiteApiStitcher`), so framework helper
lines follow exactly the adapter's own level. Reproduced locally against the
real SDK factory and log4j-core (`ComponentLoggerTest`).

**Where the governing entry comes from (factory #313, established
2026-11-07):** the instance appender's level is fixed when the instance first
looks up a name, from whatever entry covers the bare name at that moment. Only
two things create one. (1) The pak's `conf/logging.properties`: each key
(other than `MaxFileSize` / `MaxBackupIndex`) becomes an `AdapterLoggerConfig`
whose `levelForAdapterLog` is the value, reloaded on every log4j reconfigure.
(2) A Test Connection side effect: on that path the factory has no instance
appender, so `componentLogger` / the adapter logger return a bare-name logger,
and `raiseToInfo` calls `Configurator.setLevel(<bare name>, INFO)`, which
*adds* a bare-name INFO entry to the live config. Until build-sdk shipped the
file, (2) was the only writer, so a name looked up during Test Connection
reached the instance log at INFO and every other name was dropped at root
WARN: compliance's `ComplianceStitcher` (about 5 INFO lines a cycle) and
vsanperf's `CycleEngine` (its cycle summary) never appeared, while the
adapter class, `VSphereClient` and `SuiteApiStitcher` did. Those Test
Connection entries are additive, so they also copied every instance line into
`collector.log`; a properties entry by itself does not (its plain level stays
at the governing WARN). Predicted, not yet tested: after a collector restart
with no Test Connection, every INFO line of a pak without the file is
dropped, which likely explains the hot-reload gap below. Evidence (SDK 2.2
javap, proxy config, log counts):
`knowledge/context/investigations/2026-11-07-componentlogger-routing.md`.

**Scope: SDK 2.2 (9.0) and 9.1.1 only.** Both of those `AdapterLoggerFactoryImpl`
builds read the file. The 8.18.7 SDK factory never reads
`conf/logging.properties` (no `Properties.load`, no `MaxFileSize` /
`MaxBackupIndex`, no such path string anywhere in the jar; it copies the
logger's level onto the instance appender), so the file is inert there, and
8.18 routing is unchanged and unmeasured.

**build-sdk ships the file (buildkit 1.0.25):** every Tier 2 pak gets
`<adapter_kind>/conf/logging.properties` in `adapters.zip`, one line,
`<entry_class package>=INFO` (for example `com.vcfcf.adapters.compliance=INFO`),
the vendor shape (NSX-T: `MaxBackupIndex=15` then `com.vmware.adapter3.nsxt=INFO`;
no header). That covers every in-package class and the
`<adapter class>.<Simple>` framework children. adapter.yaml can tune it:

```yaml
logging:
  generate: true          # false: ship no generated file
  level: INFO             # level of the <package> line
  loggers:                # extra lines, written as key=value
    com.example.vendorclient: WARN
    MaxBackupIndex: 10    # SDK appender setting (int); MaxFileSize: 10MB also accepted
```

The SDK loads an extra `loggers:` name only when the collector's own log4j
config leaves it to root; a name that config already covers (for example
`com.integrien.*`, set to ERROR) is skipped silently. A
`conf/logging.properties` in the adapter source tree ships verbatim instead
(the stanza is then ignored with a warning; validate-sdk warns on non-ASCII
bytes and on level names log4j does not know, which the SDK skips silently).
Operators can still edit the file on the collector.

**Test Connection INFO stops reaching `collector.log`.** Test Connection has
no instance appender, so its lines only ever land in `collector.log`. With the
package entry loaded, the bare Test Connection logger now sits under that
`AdapterLoggerConfig`, whose plain level is the governing WARN: INFO stops
there, WARN and ERROR still pass. Compliance's `logInfo("Test OK: ...")`
(`ComplianceAdapter.java` ~382) and its Suite API Test Connection INFO (~426)
appear nowhere once the pak is rebuilt. Vendor paks behave the same. Put Test
Connection diagnostics that must be visible in the Test Connection result
message or log them at WARN. The investigation's technique of timing a Test
Connection by its bare-name INFO lines in `collector.log` no longer works on a
rebuilt pak.

**Test Connection no longer shadows the pak's entry (#322, buildkit 1.0.28).**
Through 1.0.27 Test Connection's `raiseToInfo` called
`Configurator.setLevel(<bare name>, INFO)` on every name it looked up (the
adapter class and the helpers it builds), adding an exact-name INFO entry
more specific than the package entry. Every instance created after it (the
add-account flow) then got INFO in its instance log for those names even
with `logging.level` DEBUG, and copied their lines into `collector.log`,
until the next log4j reload or collector restart. Since 1.0.28
`raiseToInfo` skips the raise when `governedByPakLoggingEntry` says the
pak's own file governs the name. The log4j `LoggerConfig` governing the
logger must be the root or an `AdapterLoggerConfig`, and the pak's
`conf/logging.properties` (found as the SDK finds it,
`<ADAPTER_HOME>/<jar base name>/conf/logging.properties`, from the shortest
URL of the thread context class loader, else the adapter class's own jar)
must have a key `K` equal to the name or a dotted parent, with a level
log4j knows, that is either

- loaded: `getLoggerConfig(K)` is an `AdapterLoggerConfig` named exactly
  `K` (an instance of the pak already loaded the file: a second account,
  or a Test Connection on an existing one), or
- still to load: `getLoggerConfig(K)` is the root, so the SDK adds `K`
  when the pak's first instance is created (the first account on a
  collector).

`AdapterLoggerFactoryImpl.loadAdapterLogConfigs` adds a key only while
`getLoggerConfig(key)` equals the root (9.0.2 bytecode, and the harness:
under another pak's `com.vcfcf.testpak.tc` entry a pak's own
`com.vcfcf.testpak.tc.under` key is never loaded). So an entry from
another pak's file (a parent-package key such as `com.vcfcf` a user put in
pak A's `logging.loggers`) does not stop pak B's raise (review N1 of the
1.0.28 change): a pak without the file is raised as before, and so is a
pak whose own key sits under that entry, since its key never loads.

Otherwise the raise is the old one: an instance logger (`(id) name`
always has its own exact entry, so `setLevel` only changes that entry's
level), a pak built without the file or a name outside it (Test
Connection INFO still reaches `collector.log` there), and every name on
8.18.7, whose SDK has no `AdapterLoggerConfig` and never reads the file.
The check is reflection on the logger the SDK hands back (its private
`logger` field, a log4j-core `Logger`, its `get()` and `getContext()`), no
compile-time log4j dependency; any exception or linkage error means "not
governed", the old raise. The reflective handles are looked up once per
log4j class loader, and the file's keys are parsed once per adapter class:
each call still locates the file (string work and one stat, because the
context class loader and `ADAPTER_HOME` decide which file it is) and reads
it again only when it is another file or its modification time or length
changed (review N2; `VcfCfAdapter.pakLoggingKeys`). Skipping costs no output: under the pak's entry
a bare-name INFO line never reached `collector.log` even when raised
(harness, below); WARN and ERROR still do. So Test Connection
diagnostics that must be seen belong in the result message
(`TestParam.setErrorMsg`; the framework's own failure path already does
this and logs at WARN) or at WARN. Harness:
`adapter_framework/test/com/vcfcf/adapter/TestConnectionLoggingTest.java`
against the real SDK factory and log4j-core, run by
`tests/managementpacks/test_framework_logging_harness.py` when an SDK jar
and log4j-core are present: a control applying the old raise by hand
reproduces both symptoms (DEBUG lost, instance INFO copied into
`collector.log`), the second-account and first-account scenarios show
neither, another pak's parent-package entry does not stop the raise of a
pak without the file or of one whose key sits under it, the file is read
once for repeated lookups and again after an edit, and 8.18.7 raises as
before. Not shown in the harness, only on a
collector: which thread context class loader a real Test Connection runs
with (the first-account case relies on it being the pak's, as the SDK
factory itself does, or on the adapter class's jar), and the log4j reload
timing.

**Per-adapter log file appender — classloader behavior on hot-reload
(proven empirically, synology build 16, devel 9.0.2, 2026-06-10):**

The platform wires each adapter instance's `componentLogger` handles to a
per-adapter file appender at adapter load time. When an adapter pak is
hot-reloaded (re-installed without collector restart), the logging factory
re-initializes and the **old file appender detaches** — new log calls from
the freshly loaded adapter class are not written to the adapter's log file
until the adapter completes its first `configure` cycle (which re-fires
`componentLogger` wiring). During the gap between pak load and the first
completed configure cycle the messages are absorbed by the root logger only
(typically `collector.log`).

**Operational rule:** `collector.log` is authoritative for diagnosing issues
in the window immediately after a hot-reload. Per-adapter log files resume
only once the collector has completed a full configure cycle on the new build.
If per-adapter logs appear silent post-install, check `collector.log` for the
INSTALL and first configure/collect breadcrumbs before assuming a logging bug.
A collector restart eliminates the gap entirely — the appender wires correctly
at startup. Cross-reference: `knowledge/context/framework_v2_migration.md` §15
(reload-race note).

### String properties — UNCHANGED

Use `pushStringProperty(rc, key, value)` on `VcfCfAdapter`, or
`MetricPusher.ResourceContext.property(key, value)` — both use
`new MetricKey(true, key)` correctly.

### JSON parsing — UNCHANGED

`com.vcfcf.adapter.json.SimpleJson` is included in the framework JAR.

### Rebuild the framework JAR after changes — UNCHANGED

```
cd src/vcfcf_managementpacks/
./adapter_framework/build-framework.sh
```

v2 builds with SDK jar only. If you see `cannot find symbol` for
`com.vmware.tvs.*`, that is a clean-room wall violation — do not add
`aria-ops-core` back; report it as a TOOLSET GAP.

**Which framework a pak carries (issue #214, buildkit 1.0.14).** Each pak
bundles its own `vcfcf-adapter-base.jar` in `<adapter>/lib/`, loaded by that
adapter's own class loader, so paks built on different buildkits run side by
side on one collector. Both build paths (`build-framework.sh` and
`sdk_builder._ensure_framework_jar()`, the one the buildkit uses in pak CI)
stamp the jar manifest: `Implementation-Title: vcfcf-adapter-base`,
`Implementation-Version: <buildkit version>`, `Implementation-Vendor`, and
`X-Vcfcf-Source-Commit: <factory commit>` (`-dirty` when the framework source
had uncommitted changes, `unknown` without git), and since 1.0.28
`X-Vcfcf-Sdk-Sha256: <sha256 of the SDK jar it was compiled against>`
(`unknown` when `build-framework.sh` had no hash tool). In the factory the version is
`BUILDKIT_VERSION` and the commit comes from git; in the kit both come from
the kit's `VERSION` and `SOURCE_COMMIT` files, never from git, which inside a
pak repo would name the pak's commit. `build-sdk` prints the stamp
(`framework: vcfcf-adapter-base 1.0.14 (source <sha>)`), and each adapter
instance logs it once at its first configure (`VcfCfAdapter: framework
vcfcf-adapter-base 1.0.14 (source <sha>)`). A jar built before the stamp is
reported as unversioned. Side-by-side versions are safe only while the
framework changes no JVM-wide state; `tests/test_adapter_framework_no_jvm_wide_state.py`
greps the framework source for those setters. Not done: pak-compare does not
report a framework version change between two paks.

### SSL — CHANGED in v2

v1: `HttpClientBuilder.allowInsecure(true)` was the only option, calling
an inline `insecureSslContext()`.

v2 recommended (production): `HttpClientBuilder.platformSsl(this)` —
uses `AdapterBase.getAdapterTrustManager()` / `getKeyManagers()`,
honoring the platform's certificate management.

v2 lab opt-out: `HttpClientBuilder.allowInsecure(true)` still works
but is now an explicit, documented opt-out (calls
`VcfCfAdapter.insecureSslContext()`).

#### Accepting an untrusted target certificate (2026-09-25)

Wire behaviour (bytecode, SDK 2.2 and the prod 9.1.1 appliance jars;
evidence in `knowledge/context/investigations/tls_certificate_unknown_2026_09_25.md`):

- Validate Connection runs `checkCertificate` before `test()`. The SDK
  default `onCheckCertificate` probes `getConnectionURLs(adapterConfig)`;
  the SDK default of that is `singletonList(getConnectionURL(cfg))` and
  `getConnectionURL` returns `null`, so the result is `NOT_SUPPORTED` and
  no review dialog appears. A non-empty URL list makes the platform open
  each URL over its own `HttpsConnection` + instance `CustomTrustManager`
  and return an untrusted chain to the UI as "Review and accept
  certificate"; `test()` waits for the accept.
- The collector's certificate-chain task
  (`Collector.handleGetAdapterSourceCertificateChain`) also calls
  `getConnectionURLs` on the running instance.
- Accepted certs are stored per adapter instance
  (`ResourceConfig.getTrustedCertificates()`) and loaded into the instance
  `CustomTrustManager` by `initTrust` before `configure`/`test`/`discover`,
  so `getPlatformSslContext()` / `platformSsl(this)` trust them with no
  transport change.
- `getCertificateRenewalUrls()` is consumed by
  `NonDisruptiveCertificateHandler`: it builds a throwaway instance (no-arg
  constructor, then `configure(adapterConfig)`), reads the set (`null` or
  empty logs `"Adapter certificate renewal url set is empty"`), keeps URLs
  whose `new URL(u).getHost()` matches the failing endpoint, and GETs each
  expecting JSON `{"jwt_token": ...}` carrying `certificate_chain` and the
  old thumbprint. That is a VCF-component renewal protocol; third-party
  targets (vCenter REST root, DSM, UniFi) are not expected to serve it, so
  for them renewal fails and the admin re-accepts via Validate Connection.
  **The framework therefore does not override `getCertificateRenewalUrls()`**
  (decision 2026-09-25, framework review W2): declaring the review URLs
  there would buy no renewal, and each unknown-certificate event on a saved
  instance would cost a throwaway adapter plus `configure()` (whose HTTP
  client is never discarded) and a GET to the target. Consequence: the
  collector keeps logging DEF-005's `"Adapter certificate renewal url set
  is empty"` for framework adapters. That line is harmless; it only means
  non-disruptive renewal is not attempted. Revisit only for a target that
  serves the renewal endpoint (a pak can then override the method itself).
- Hostname: `CustomTrustManager` extends `X509ExtendedTrustManager`, so JSSE
  does not add its endpoint-identity check, and its overloads do PKIX chain
  validation only. Setting the JDK default `HostnameVerifier` explicitly is
  a no-op (`HttpsURLConnection` recognises the default by class and leaves
  the name to the trust manager), and `java.net.http.HttpClient` has no
  verifier to set. So on `getPlatformSslContext()` / `platformSsl(this)` the
  chain is validated but the name is not matched to the host dialed, on
  either client (compliance build 93). The platform's review probe does
  check the name (`getVerifier()`, `CustomHostnameVerifier`).
  **Opt-in name checking (issues #185, #206, buildkit 1.0.17):**
  `getPlatformSslContext(String dialledHost)` and
  `HttpClientBuilder.platformSsl(this, dialledHost)` wrap the platform trust
  manager (`com.vcfcf.adapter.http.CertificateNames.nameCheckingContext`):
  the platform chain check runs first, unchanged (an untrusted chain still
  fails with the platform's own exception, so the accept dialog applies),
  then the leaf must carry the dialled host (IP SAN for an IP; DNS SAN, or
  the CN only when there is no DNS SAN, for a name; RFC 6125 wildcards),
  during the handshake, before any credential is sent. The host is fixed
  when the context is built, never read from the connection: BouncyCastle
  JSSE on 9.1.1 collectors reports no peer host on `HttpsURLConnection`
  sockets (compliance build 94). A blank or unusable host (a URL, a path,
  `?`, `#`, `@`, a Unicode name not in its punycode xn-- form) refuses every
  handshake with `CertificateNames.NO_HOST_MESSAGE`. For `HttpsURLConnection` paths
  (JAX-WS, raw SOAP) also call `CertificateNames.secure(conn, factory)`,
  which sets the strict always-false `strictHostnameVerifier()` so the JDK's
  own name check is final as well. The no-argument forms are unchanged, so a
  pak that does not opt in behaves as before. The Suite API hop
  (`openPlatformConnection`) is never name checked (loopback exemption: it
  keeps trust-all and ignore-hostname, see "SSL / hostname verification"
  below). An account entered by IP passes only when the certificate lists
  that IP; accepting the certificate does not fix a name mismatch.

Framework surface (`VcfCfAdapter`): `certificateCheckUrls(ResourceConfig)`
hook (default empty; called on an UNSAVED config, derive everything from
the argument), a `getConnectionURLs` override fed by it (falls back to
the SDK default when empty; it applies no allowInsecure logic itself, that
is the hook's job), and `onTest` maps a trust failure in the cause chain to
a readable message (the hook is consulted only after a trust failure is
found, and any `Throwable` from it means "no prompt"). Since buildkit 1.0.17
(issue #205) that default text is neutral: it points at the accept dialog
("open the account and click Validate Connection to review and accept the
certificate", "enter the host by the name on its certificate") and names
Allow Insecure SSL only when `describesAllowInsecure(config)` is true, which
by default reads the pak's describe (`onDescribe()`, once per instance) for
an `allowInsecure` identifier on the tested adapter-instance kind. The
describe, not the stored config, decides: an account saved before a pak
dropped the field still stores it. A certificate NAME failure gets its own
default text (`certificateNameFailureMessage`): a certificate that does not
carry the host dialled (`CertificateNames.isNameMismatch`, from the opt-in
check or the JDK's; "the certificate does not name <host>; enter the host by
a name on the certificate; accepting the certificate does not fix a name
mismatch", host read by `CertificateNames.mismatchedHost`), or a name check
with no usable host (`CertificateNames.isNoUsableHost`; set the host, a
Unicode name in its punycode xn-- form). The name is checked only after the
chain passed, so `findCertificateTrustFailure` never sees these; without
this branch the admin got raw TLS text such as `(certificate_unknown) No
subject alternative name matching ...` (framework review B1, 2026-10-24).
A pak replaces any of the three texts by overriding
`certificateFailureMessage(Throwable failure, ResourceConfig config, String
defaultMessage)`, called only for a certificate failure; `null` or blank
keeps the default, and anything it throws is logged and the default kept,
except a `VirtualMachineError` or a thread kill (`isThreadKill`, matched by
class name, issue #242), which are rethrown; an interrupt has the thread's
interrupt status restored. Compliance's workaround (rethrowing without the
cause and the PKIX strings so the framework does not rewrite them) keeps
working; a compliance build can drop it once it uses
`getPlatformSslContext(host)`, since its wrong-name failures then reach the
hook with `isNameMismatch` true. Two parsers read the
`allowInsecure` identifier, from either the legacy free-text value or the
`enum="true"` pulldown:

- `parseAllowInsecure(v)` / `isAllowInsecure(rc)`: strict, insecure only
  for `true` (trimmed, any case). Versus the legacy untrimmed
  `"true".equalsIgnoreCase(v)`, the only stored values that change are
  `true` with surrounding whitespace (`" true"`, `"TRUE "`): secure today,
  insecure after adoption.
- `parseAllowInsecureLegacyNotFalse(v)` / `isAllowInsecureLegacyNotFalse(rc)`:
  bit-for-bit the legacy `!"false".equalsIgnoreCase(v)`, untrimmed (absent
  or blank = insecure, only an exact `false` in any case validates). No
  stored value changes.

With the pulldown, new instances only store `true` or `false`, which both
parsers read identically; the difference is only ever about values stored
before the pulldown.
Pulldown XML used by the framework family:

```xml
<ResourceIdentifier key="allowInsecure" nameKey="N" type="string"
                    required="false" dispOrder="N" default="false"
                    enum="true">
  <enum value="false" displayOrder="1"/>
  <enum value="true" displayOrder="2"/>
</ResourceIdentifier>
```

Pak adoption (sdk-adapter-author; recorded 2026-09-25, not yet applied).
Default: Scott approved flipping the TLS default to secure for the template,
synology and unifi (template#8, carried to both paks; verbatim record:
`knowledge/context/approvals/2026-09-25-scott-decisions.md` item 15), so
every pulldown uses `default="false"`. The default applies to new instances only; stored
values keep their meaning per the Parse column.

| Pak | `certificateCheckUrls` returns | `allowInsecure` describe.xml | Parse (stored values that change meaning) |
|---|---|---|---|
| compliance | `https://<vcenter_host>:443` (REST, VAMI `/api/appliance`, SOAP `/sdk` all on 443) | free text, default `false`: switch to pulldown | `isAllowInsecure(rc)`; only padded `true` changes (secure to insecure) |
| synology | `https://<host>:<port>` (port default 5001) | free text, default `true`: switch to pulldown, default `false` | today `!"false".equalsIgnoreCase(v)`. Use `isAllowInsecureLegacyNotFalse(rc)`: nothing changes. If `isAllowInsecure(rc)` is used instead, these stored values flip from insecure to secure: absent, blank or whitespace, `false` with surrounding whitespace, and any other non-`true` text (`yes`, `1`); such an instance then validates certificates and fails collection until the admin accepts the certificate or picks `true` |
| unifi | `https://<host>:<port>` (port default 443) | free text, default `true`: switch to pulldown, default `false` | `isAllowInsecure(rc)`; only padded `true` changes (secure to insecure) |
| vcommunity, vcommunity-os, vcommunity-vsphere | `https://<host>:<port>` (vCenter; `port` is an integer identifier, default 443) | already a pulldown | `isAllowInsecure(rc)`; only padded `true` changes |
| sdk-template repo | `https://<host>:<port>` | free text, default `true`: switch to pulldown, default `false` | `isAllowInsecure(rc)`; only padded `true` changes |

Every override returns empty when the pak's chosen parser says insecure, or when the host identifier is blank, and reads only
from the passed `ResourceConfig`.

### ForeignResourceResolver — API changed in v2

v1: `new ForeignResourceResolver(suiteAPIClient, logger)` — required
an aria-ops-core `SuiteAPIClient`.

v2: `new ForeignResourceResolver(bridge, logger)` where `bridge` is a
`ForeignResourceResolver.SuiteApiBridge` functional interface. The adapter
supplies the lambda that calls its pak-bundled Suite API client. The
framework no longer compiles against any TVS or Suite-API artifact.

## Pak signing roadmap

**Current (Phase 2):** paks ship unsigned via the VCF Content Factory
bundle pipeline. On 9.0.x and 9.1.x the appliance installs unsigned paks
**only when the cluster-wide "Allow unsigned PAK installation" toggle is
on**; 8.18 has no such toggle (`investigations/2026-10-23-compliance-8-18-feature-check.md` row 1) (Admin UI
`/admin`, Administrator Settings, Security Settings; CaSA marker file
`/storage/db/casa/unsigned_pak_allowed`). With the toggle off, every
upload fails with `unsigned_pak_installation.not.allowed`, whatever
`ignoreSignatureChecking` says.

> **Correction, 2026-10-14.** This section used to say the appliance
> accepts unsigned paks without admin override, citing 42 unsigned installs
> in the devel corpus (`cleanroom-spec/spec/16-platform-install-and-signing.md`).
> That was a lab artifact. devel had the toggle switched on by hand on
> 2026-04-17 (CaSA audit log), and prod also has it on. A fresh 9.1.1
> install (devel_9_1) came up with it off and refused every factory pak.
> The default is off on 9.0.x and 9.1.x. Third-party paks cannot be
> "trusted signed": the platform only trusts VMware/Broadcom signatures, so
> a self-signed pak still needs the toggle. Evidence:
> `knowledge/context/investigations/2026-10-14-unsigned-pak-policy-9-1-1.md`.

**Future — self-signed:** generate a VCF Content Factory keypair, sign
paks with it, include `signature.mf` + `signature.cert`. The appliance
will report `signed: true, signatureValid: true, certificateUntrusted:
true` — proves provenance but doesn't achieve platform trust.

**Future — marketplace:** for paks promoted through the VMware/Broadcom
marketplace, Broadcom re-signs with their trusted key.

## Implementation status

This is an **architecture** doc: it describes how the Tier 2 framework
works, which is durable. It deliberately does **not** track per-adapter
build numbers or phase status — that rots fast and belongs where it stays
current, not embedded in a stable reference doc (see
`knowledge/lessons/no-volatile-status-in-reference-docs.md`):

- **Per-adapter build state:** the SDK reviews
  (`knowledge/context/reviews/<adapter>-build-<N>.md`).
- **Current (v2) design surface:** `knowledge/designs/vcfcf-base-v2-adapterbase-rehome.md`
  plus the per-adapter v2 migration designs under `knowledge/designs/sdk-adapters/`.
- **Historical:** `knowledge/designs/tier2-mp-architecture-plan.md` is the **v1**
  implementation plan — it predates this framework and still describes the
  retired `UnlicensedAdapter` / `aria-ops-core` design. Read it for history,
  **not** as a current target.

This document describes the **v2** framework.

## Ambient Suite API stitching transport

Added in the same session as v2, under `com.vcfcf.adapter.stitch`:

**Credential resolution order (implemented in `SuiteApiStitchClient.Builder`):**
1. Explicit — `host`/`username`/`password` from adapter config. Use for remote collectors.
2. Ambient — read `maintenanceuser.properties` via `AmbientCredential.load()` (path resolution: system property `vcfcf.suiteapi.credential.path` → hard-wired default `/usr/lib/vmware-vcops/user/conf/maintenanceuser.properties`), decrypt via SDK `Crypt`. Targets `https://localhost/suite-api/`. **Do not derive path from `CommonConstants.VCOPS`** — that field is the display name `"VCF Ops"`, not a filesystem path (live bug: build 43, 2026-06-10; see `knowledge/lessons/sdk-constants-are-display-names.md`).
3. Neither resolves — `IllegalStateException` with actionable message.

**GET failures and Accept (issue #201):** `get(path)` sends
`Accept: application/json`; `get(path, accept)` sends the caller's value
(`null` or blank means JSON; a value with a control character is refused
before anything is sent). Use `*/*` for endpoints that return a raw body,
such as `GET /api/configurations/files?path=SolutionConfig/<name>.xml`. A
non-2xx answer throws `SuiteApiHttpException`, an `IOException` subclass, with
`getStatusCode()`, `getApiErrorCode()` (the JSON body's numeric
`apiErrorCode`, or `null`) and `getBodyExcerpt()` (at most 512 characters,
control characters replaced). The message keeps its shape (`Suite API GET
<url> HTTP <status>`) plus ` apiErrorCode <n>` when present; the body is not in
the message. Example: the configuration-file store answers a missing file with
HTTP 400 and `apiErrorCode` 1501, so a pak can now tell it from any other bad
request (compliance and vcommunity treat every 400 and 404 as absent today).

**What the client logs (issue #227):** the credential mechanism
(`explicit` or `ambient`), the ambient source label and the endpoint, never
the principal (the Suite API account name) and never a credential value. The
401 and no-token exception messages carry the mechanism only. Paks no longer
need a `principal=` redaction rule for framework output.

**FIPS constraint (hard rule):** The 9.1 collector JVM runs
`-Dorg.bouncycastle.fips.approved_only=true`. Never hand-roll the cipher.
Always use `Crypt.getDefaultCrypt().decrypt(encryptedPassword)` from
`com.integrien.alive.common.security.Crypt` (ships in `vrops-adapters-sdk.jar`).
The class is `@Deprecated` in the SDK jar but is still the only supported
decryption path for this credential file. `@SuppressWarnings("deprecation")`
is applied at the call site in `AmbientCredential.decryptWithPlatformCrypt()`.

**Token lifecycle:** A bearer token is acquired lazily on the first call and cached
for the lifetime of the `SuiteApiStitchClient` instance. On HTTP 401, the token
is re-acquired and the failed request is retried exactly once (per
`specs/20-suiteapi-client-behavioral-contract.md` §1/§2). The cached token is
released in `discard()` — failures are logged WARN and swallowed (the platform's
token TTL is the safety net, per §3). Release is always attempted even on the
cancellation path.

**Closed state (issue #217):** `close()` (and `discard()`, now the same call)
also marks the client closed. A closed client never acquires a token again:
`get` throws an `IOException` saying the client is closed, and `pushStats`,
`pushProperties`, `addChild` / `addChildren` and `findSingletonResourceId`
send nothing and log one WARN for the first refused call (DEBUG after that).
`isClosed()` reports it; the `SuiteApiStitcher` facade has `close()` and
`isClosed()` too. Before buildkit 1.0.14, a cycle still running on a client
its adapter had replaced on reconfigure logged in again and left a token
behind. Every shipped pak already retires a stitcher after discarding it, so
none changes behaviour beyond losing that stray login.

**SSL / hostname verification: vendor-mirror transport (DEF-005, issue #215):**

ALL Suite API calls (loopback and explicit/remote) go through
`VcfCfAdapter.openPlatformConnection(url)`, an `HttpsURLConnection` wired to
mirror `aria-ops-core` `SuiteAPIClient.getClientConfigBuilder()` exactly
(bytecode: `knowledge/context/api-surface/casa-injected-vs-raw-client.md` §3).
No loopback/remote peer-gating: the vendor does not gate, so neither do we.

- **Mode signal:** environment variable `IS_FIPS`, `Boolean.valueOf`
  semantics (vendor `Constants.FIPS_MODE_ENABLED`, and `SSLOptions.IS_FIPS`).
  Nothing else decides the mode. `-Dorg.bouncycastle.fips.approved_only` is
  printed as a diagnostic in the mode line but is not a signal: no vendor
  class on this path reads it. The mode, and the signal that chose it, is
  logged once per adapter instance at INFO. The dispatch is the static
  `applySuiteApiTransport`, unit-tested in both directions.
- **Non-FIPS** (`IS_FIPS` not `true`): trust-all (`insecureSslContext()`) +
  all-true `HostnameVerifier`. Vendor: `verify("false")` + `ignoreHostName(true)`.
  No cluster file is read.
- **FIPS** (`IS_FIPS=true`): the socket factory the vendor's
  `useClusterTruststore(true)` builds (`vcops-suiteapi-client`
  `HttpClientFactory` → `SSLOptions.getSSLOptions(VROPS_CLUSTER)` →
  `vROpsSSLSocketFactory`), + all-true `HostnameVerifier`. Vendor:
  `verify("true")` + `ignoreHostName(true)`. Inputs (bytecode detail in
  `knowledge/context/api-surface/casa-injected-vs-raw-client.md` §3):
  - options file: `$STORAGE/vcops/user/conf/ssl/secure-communications.properties`
    (`STORAGE` from the environment, else a system property); every key
    read as `inter_cluster.<key>` then `default.<key>`;
  - required keys `protocol`, `store_type`, `algorithm`,
    `supported_protocols`, `supported_cipher_suites` (`%all%` = JRE
    defaults; `TLS_RSA*` suites dropped in FIPS); `truststore` (and the
    optional client `keystore`) with `%VAR%` / `$VAR` substitution;
  - passwords `truststore_password` / `keystore_password`: `.encrypted`
    (SDK `Crypt`) before plain; the sentinel `%truststore_password%` /
    `%keystore_password%` redirects to `storePass.properties`
    `ssltruststorePassword` / `sslkeystorePassword`, `.encrypted` first;
  - context: `SSLContext(protocol)`, truststore as `store_type`,
    `TrustManagerFactory(algorithm)`, client keystore (if set) as
    `KeyStore.getDefaultType()` with `KeyManagerFactory(algorithm)`; every
    socket restricted to the configured protocols and cipher suites.
  The factory is cached per adapter instance and rebuilt when the
  modification time or size of the options file, `storePass.properties`,
  the truststore or the keystore changes (vendor: options once per JVM,
  context reloaded when the truststore's `lastModified` moves). Any
  unreadable or incomplete input throws an `IOException` naming the file
  and key and logs one WARN per instance; there is **no** fallback to
  trust-all. Where the vendor would carry on with an empty trust store and
  fail every handshake, the framework fails first and says why. The Suite
  API call fails; `SuiteApiStitchClient` logs and swallows it, so
  collection continues without stitching.
- **Why not the platform TOFU manager:** `CustomSSLSocketFactory` /
  `CustomTrustManager` never persist trust for framework adapters ("Adapter
  certificate renewal url set is empty") and PKIX-fail every cycle (DEF-005;
  `knowledge/lessons/suite-api-stitch-ssl-tofu-vs-java-http.md`).
- **Retired:** `java.net.http.HttpClient` on the Suite API path.
  `VcfCfAdapter.insecureSslContext()` remains the explicit lab opt-out for
  target-system connections and the non-FIPS Suite API trust half.

`isLoopbackUrl(String)` is informational only (used for the builder INFO log).

`HttpClientBuilder.platformSsl(this)` is correct and unchanged for target-system
(vCenter, NAS, etc.) connections — this SSL note applies only to the Suite API
stitching transport.

**Adapter opt-in (zero transport code required):**
```java
// In configureAdapter():
stitcher = SuiteApiStitcher.create(this, componentLogger(SuiteApiStitcher.class));
// — or remote-collector fallback:
stitcher = SuiteApiStitcher.createExplicit(this, componentLogger(SuiteApiStitcher.class), host, user, pass);

// In collect():
stitcher.pushProperties(foreignResourceUuid, props, System.currentTimeMillis());

// Link a foreign child under the pak's own shared singleton (additive POST).
// Look the singleton up every cycle (one local GET); never cache its id across
// cycles. true from addChild means "request accepted", not "linked".
String worldId = stitcher.findSingletonResourceId(ADAPTER_KIND, "MyWorld");
if (worldId != null && stitcher.addChild(worldId, foreignChildUuid)) {
    logger.info("Link to MyWorld requested (accepted by Suite API)");
}

// In onDiscard():
if (stitcher != null) stitcher.discard();
super.onDiscard();
```

**Relationships through the Suite API: POST adds, PUT replaces.**
`addChild(parentId, childId)` / `addChildren(parentId, ids)` issue
`POST /api/resources/{parentId}/relationships/children` with body
`{"uuids":["<childId>", ...]}` (operation `addRelationship`; path, verb and
`uuid-values` body are identical in the 9.0 and 9.1 operations-api specs).
The `PUT` on the same path (`setRelationship`) removes every existing child
and substitutes the body, so when several adapter instances share one parent
(a pak-level singleton each instance links its own vCenter or target to),
each instance's PUT would wipe the others' links and the last instance to
collect would win. The stitcher exposes no PUT/replace variant on purpose.
Spec facts to design around: the add is asynchronous (204 means accepted,
read `GET .../relationships/children` back to confirm), so a `true` return
means "request accepted", not "linked", and should be logged that way; children that would
form a cycle are skipped; 404 only when every UUID in the body is invalid.
Repeat-add of an existing edge is not described in words by the spec; the
first live use must confirm one edge remains after several cycles. Error
posture matches `pushStats`: one 401 retry, every failure logged at WARN and
swallowed, the call returns `false`. Blank or non-UUID ids are skipped with a
WARN before anything is sent (logged truncated, control characters stripped);
ids are trimmed and lowercased before duplicates collapse, and a child equal
to its parent is skipped with a WARN. Because `pushProperties`, `pushStats`,
`addChild` / `addChildren` and `findSingletonResourceId` repeat every cycle,
a failure of any of them is logged as one WARN line with the exception class
and message and its stack trace only at DEBUG. The one exception: the first
time a client sees an unexpected exception class (anything but the
`IOException` family and interrupts, a malformed response included) for an
operation, that line carries the stack trace at WARN; later ones are one line
(issue #192; until buildkit 1.0.14 the push methods logged a full trace every
cycle). An interrupt during a push restores the thread's interrupt flag.

**Known limitation: nothing removes these edges.** An edge added through
`addChild` / `addChildren` persists until something deletes it with
`DELETE /api/resources/{parentId}/relationships/children/{childId}`
(operation `deleteRelationship`; asynchronous, 204/404, identical in the 9.0
and 9.1 specs). The facade does not wrap that call today. A target dropped
from an adapter instance's scope (for example a vCenter removed from its
configuration) therefore stays a child of the shared parent, and any roll-up
over the parent's children keeps counting it, with no error anywhere. A pak
whose scope can shrink owns that cleanup, or records the stale edge as a
known limitation in its design.

`findSingletonResourceId(adapterKind, resourceKind)` runs
`GET /api/resources?adapterKind=..&resourceKind=..`, keeps entries whose
`resourceKey` kinds match the trimmed arguments exactly (case-sensitive),
and returns the `identifier` (lowercase) only when exactly one matches and it
is a UUID. Zero (normal on the first cycle, before the platform has created a
newly discovered resource; also a wrong kind key) or more than one (never
guesses) logs a WARN and returns `null`; so does a partial result page
(`pageInfo.totalCount` larger than the entries returned, so other matches may
sit on an unread page) and any query failure. A response with no usable
`totalCount` (`pageInfo` absent, `totalCount` absent, non-numeric or
negative) is trusted as complete and its single visible match is returned
(the server filters by kind and the default `pageSize` is 1000). Look the
singleton up every cycle and do not cache its id across cycles, as in the
sample above. A singleton that was deleted and recreated (pak reinstall,
admin delete) gets a new id, and clearing a cached id only when `addChild`
returns `false` does not catch that: the add is asynchronous, so a POST to
the deleted parent's id may be accepted (2xx) and dropped later, leaving the
stale id cached for the life of the collector while the adapter logs success
every cycle. The lookup is one GET against the local Suite API, so repeating
it each cycle costs nothing worth saving. `ForeignResourceResolver` is not used for
this: its `ResourceEntry` carries no Suite API UUID (it yields SDK
`ResourceKey`s for the SDK relationship route).

**Which relationship route.** Edges the adapter reports in its own collect
result go through `RelationshipBuilder` (own parent: `setRelationships`, full
set per parent; foreign parent: additive). A parent shared across adapter
instances, linked by each instance to its own child, goes through
`addChild`. Whether an SDK full set emitted for the same parent removes
children added through the Suite API is unverified; do not mix the two
routes on one parent until a live install shows it is safe.

Empirical basis: `knowledge/context/investigations/suiteapi_ambient_auth_devel_2026_06_09.md`
(devel 9.0.2 + prod 9.1 confirmation). Remote-collector caveat documented in that file.

### Stitcher reads, events and numeric properties

Three additive calls, written for a port of a third-party Python pack to the
Java framework; no existing call changed. Guards:
`adapter_framework/test/com/vcfcf/adapter/stitch/SuiteApiStitchQueryEventsTest.java`
and the golden String bodies in `SuiteApiStitchBatchTest.java` (both run by
`run_stitch_tests.sh`, green on the 8.18.7, 9.0.2 and 9.1.1 jars at
`--release 11`).

**`post(path, jsonBody)`: read-style POST queries only.** Returns the body.
For the queries the Suite API only offers as POST: `/api/resources/query`,
`/api/resources/stats/latest/query`, `/api/resources/properties/latest/query`,
`/api/resources/stats/query` (body shapes `resource-query`,
`latest-stat-query`, `properties-query`, `stat-query`, identical in the
8.18, 9.0 and 9.1 specs). The path is checked against an allowlist before a
token is fetched or a connection is opened: one or more `/`-separated
segments of `[A-Za-z0-9_-]` (a UUID segment fits), the last exactly `query`,
then at most one query string of `key=value` pairs joined by `&` (keys
`[A-Za-z0-9_]`, values `[A-Za-z0-9_.,:-]`). Anything else is
`IllegalArgumentException`: a `#` fragment (the old suffix check let
`/api/events/bulk#/query` through, and the fragment never reaches the wire,
so the request went to `/api/events/bulk`), `;`, `%`, `\`, a `.` or `..`
segment, an empty segment, whitespace, a control character, an absolute
URL. It is not a write path; pushes keep their own calls, which never throw
and isolate bad entries.

The response body is read whole into memory, up to a cap:
`POST_MAX_RESPONSE_BYTES_DEFAULT`, 8 MiB, or the `post(path, jsonBody,
maxResponseBytes)` overload. A larger body throws
`SuiteApiStitchClient.ResponseTooLargeException` (an `IOException`; the
message names the cap and the URL, never any of the body). The default comes
from the one collector heap measured
(`investigations/2026-11-06-collector-jvm-sizing.md`: `-Xmx1024m`, about
65 MB for a new adapter instance): decoding costs about three times the body,
so 8 MiB keeps one query under half that budget. A Cloud Proxy's heap is not
measured. The connect and read timeouts are 30 s each, shorter than the 120 s
the batch pushes allow. A query over many resources can exceed both: bound
the resource ids per query and use `page`/`pageSize` where the endpoint takes
them (`/api/resources/query` does).

Otherwise `get`'s contract exactly: cached token, one re-acquire and retry
on 401, the `openPlatformConnection` transport, `Accept: application/json`,
no other retry, a non-2xx answer as `SuiteApiHttpException` (message
`Suite API POST <url> HTTP <status>[ apiErrorCode <n>]`, the shape
compliance's `OverridesStore` regex depends on for GET), a closed client as
an `IOException` without a token. Neither body is logged (nothing is logged
on success) or put in an exception message; only the server's sanitized
error excerpt rides the exception. Whether these endpoints answer the ambient
identity on 8.18.7 and on a Cloud Proxy is untested; the compliance pak's
ambient session already called `/api/resources/properties/latest/query` and
`/api/resources/query` on devel 9.0.2
(`investigations/suiteapi_ambient_auth_devel_2026_06_09.md`).

**`pushEvents(Collection<SuiteApiEvent>)`.** `POST /api/events/bulk`,
body `{"event":[...]}`, fields in the spec example's order, optional ones
omitted when unset. Never the `/adapterkinds/{kind}` variant (400,
`apiErrorCode 1514` for GENERAL kinds). Known
(`investigations/vcommunity-notification-events-foreign-vm.md`, 9.x devel,
2026-06-22): 200 with an empty body; `DIAGNOSTIC` onto another adapter's VM
lands on its timeline about 45 s later; `NOTIFICATION` in the same shape is
answered 200 and silently discarded. So `pushEvents` refuses `NOTIFICATION`
(not sent, counted dropped, one WARN pointing at `DIAGNOSTIC`). Whether it is
also discarded on a pak's own resource is untested; it is refused on every
resource because the facade cannot tell a pak's own resource from a foreign
one. The investigation saw no `NOTIFICATION` event anywhere on the instance,
which supports refusing it by default. Also refused and counted: null event,
non-UUID id, null or blank message, a start time before 2000-01-01 (the
spec's floor for `startTimeUTC`; start is always sent, so an event never
silently starts in 2000), and a set cancel time before 2000-01-01. The
cancel-time floor is the framework's rule, not the spec's: the spec floors
only `startTimeUTC`, and its examples send `"cancelTimeUTC":0` for an event
that is not cancelled, so a cancel time of 0 or less is treated as unset and
not sent. `SuiteApiEvent` offers the spec's types minus `HARD_THRESHOLD`
(needs `key`/`htType`/`value`), its seven severities (XML name `severity` on
8.18, `criticality` on 9.0 and 9.1; JSON `severity` everywhere), and the six
diagnostic subtypes all three lines list (9.0 adds `TROUBLESHOOT`, 9.1
more). The REST event has no auto-cancel or watch/cancel cycle counts: those
are the Python SDK collect result's; the analogues are
`managedExternally(false)` and not re-pushing (whether a GENERAL adapter's
event is cancelled this way is untested), or `managedExternally(true)` and
`cancelledAt(t)` (same message plus `cancelTimeUTC`, the spec's cancel).
Chunked at 100 events and about 1 MB (conservative, not measured); never
throws; a 401 is retried once; any other failure is one WARN naming each
target resource once (first three) and stops the call (no per-event re-send:
events are validated, so a refusal is more likely the request's than one
entry's). Message text never reaches a log line. **Unknown:** a per-request
limit, whether one bad event fails the whole request (the answer has no
per-event result), and the lifecycle of a `managedExternally:false` event
from a GENERAL adapter.

**Numeric properties: `pushTypedPropertiesBatch`, `pushTypedBatch`.** Values
`String` or `Number`. A string is sent as `"values":["..."]`, a number as
`"data":[<double>]`, the `property-content` schema's two mutually exclusive
arrays and the spec's own example (`"statKey":"config|num|processes",
"data":[93.0]`, 8.18, 9.0 and 9.1). **Every number is sent as a double**
(`format: double` in the schema on all three lines), written as
`Double.toString(n.doubleValue())`: `5` goes out as `5.0`, `0.1f` as
`0.10000000149011612`, and a `BigDecimal` with a fractional part is rounded
to the nearest double. An integer value whose magnitude exceeds 2^53
(9007199254740992), a `Long` byte counter or a microsecond epoch for
example, has no exact double, so it is dropped and counted rather than sent
as a different number (`Long`, `Integer`, `Short`, `Byte`, the atomic and
adder longs, `BigInteger`, and a `BigDecimal` with no fractional part). Send
a `String` when the exact value matters. Null, NaN, infinite (after
`doubleValue()`, so a too-large `BigDecimal` too) and any other type
(`Boolean` included) are dropped and counted, never sent. `pushPropertiesBatch`
and `pushBatch` are unchanged and stay `String`-only (a raw map smuggling a
number into them is still dropped, never sent as `data`); they pass the
serializer's `typed` flag as `false` and keep the String-only entry builder
they had before. With string values the typed calls produce byte-identical
bodies. Same endpoint, chunking, id handling and failure rules as the string
batch. Keep one type per key: what a numeric sample does to a key whose
earlier samples are strings, or the reverse, is untested.

**Compatibility proof (2026-11-12).** `SuiteApiStitchBatchTest`'s golden
test pins the exact requests `pushPropertiesBatch`, `pushBatch` and the 400
per-id fallback send, for a map carrying `""`, control characters, `"`,
`\`, a non-BMP character, U+2028 and a key needing escapes. The expected
bodies were captured from `origin/main` before typed properties existed, and
the same test passes against that tree and against this change. Earlier, the
calls compliance and vsanperf make (`create`, `get`, `get(path, accept)`,
`pushProperties`, `pushStats`, the three batch pushes with chunking and the
400 per-id fallback, `addChild(ren)`, `findSingletonResourceId`, `discard`)
were also driven through both trees against one scripted server (22
requests, every method, URL, header and body, and every log line identical;
a scratch harness, not committed). Both paks' scratch copies pass
`validate-sdk --require-sdk-compat` (9.0.2, 8.18.7, 9.1.1 legs) and
`build-sdk` (zero pak-compare BLOCKINGs, stock-id guard passed) on a kit
built from the change.

## Changelog

| Date | Change |
|---|---|
| 2026-12-14 | **Buildkit 1.0.30: a project `lib/` jar carrying SDK classes is refused in a release build, warned in a hand build (factory #350); the kit's view and report loaders pick up #361 and #359.** Every `<project>/lib/*.jar` joins the primary compile classpath, every compat leg and the pak, and the #343 known-jar check looked only at `--sdk-jar` and `--sdk-compat-jar`, so an SDK jar dropped into `lib/` (renamed or not) was compiled against and shipped unreported. `_check_project_lib_jars` now reads each lib jar's entries for classes under `com/integrien/alive/common/adapter3/`, including a multi-release `META-INF/versions/<N>/` copy (review W1), and follows each jar's manifest `Class-Path` transitively to files outside `lib/` (review N3); a hit or an unreadable file raises `SdkJarRejected` in a release run (`--release`, `--require-sdk-compat`, `VCFCF_SDK_COMPAT_REQUIRED=1`; a validate-sdk error) and prints one boxed warning in a hand build, which goes on. Runs in build-sdk beside the known-jar check and in validate-sdk. Also in the kit: the view reverse path keeps `isStringAttribute`, string-column bounds and `isProperty` (#361), and the report loader scans its view and dashboard folders once per load (#359); neither changes a pak built from existing YAML. Rule and tests: "SDK classes in a project `lib/` jar" under "Known jars only in a release build". **Versioning:** `BUILDKIT_VERSION` 1.0.30 (bumped, not yet released). **Adapter adoption:** none; no registered pak has a `lib/` jar (all nine clones checked by the framework review, 2026-12-14). |
| 2026-11-14 | **Buildkit 1.0.29: report feature floors; `feature_fallback` on bundled reports.** 8.18.7 refuses `<FontColor>` in a CoverPage `<ContentFormatting>` (`cvc-complex-type.2.4.d`; the pak installer drops that template and reports success; 9.0.2 and 9.1.1 import it). `check_bundled_version_floors` now fails a bundled report whose `font_color` floor (9.0.2, `reports/loader.REPORT_FEATURE_MIN_OPS_VERSION`) is above the oldest supported line, naming the report, section, element and floor, unless the report sets `feature_fallback: {font_color: omit}`; then `apply_bundled_report_fallback` ships it without the element below the floor and with it once the line rises, printing `build-sdk: FEATURE OMITTED: report '<name>': font_color ...` (`validate-sdk` the same). The oldest line `9.0` reads as 9.0.0 and still omits. ReportDef methods only, so no new kit rewrite rule: the kit's `reports_loader.py` copy carries the table. No `--sections`-style override. Reference: `wire-formats/template_fidelity_wire_format.md` §Feature version floors. **Versioning:** ships in 1.0.29 (not tagged; not bumped). Published kits ignore the floor and ship the element, which 8.18.7 drops. **Adapter adoption:** the vCommunity Java port's 5 VOA templates with `font_color` add the key (or drop the field) before building on 1.0.29; no registered pak bundles a report with it. |
| 2026-11-14 | **Buildkit 1.0.29: a Tier 2 pak's `manifest.txt` `vcops_minimum_version` is `8.18.0` (was a hardcoded `8.0.0`).** Owner decision: the minimum is 8.18.x (tested on 8.18.7), not 8.18.7. `_pak_minimum_ops_version` derives it from the oldest `_SDK_COMPAT_LINES` entry's major.minor, so retiring 8.18 moves it; the content and Section floor gates keep keying on the tested line 8.18.7 exactly. Install side: every lab line is at or above it (8.18.7, 9.0.2, 9.1.1), and the source vCommunity 0.8.1 pak, whose manifest already says `8.18.0`, installs on all three, so the change cannot make a pak uninstallable there. Whether the pak manager refuses an instance below the declared minimum is not established from evidence (its source is not in the repo); the field is listed among the pre-install checks (`cleanroom-spec/audit-log.md`). Tier 1 MPB paks keep their own `8.10.0` (`builder.py`, matched to MPB-built paks; a different constant, unchanged). **Versioning:** 1.0.29, unreleased. **Adapter adoption:** the next build of every pak carries it; no source change. |
| 2026-11-14 | **Buildkit 1.0.29: the pak content gate; each symptom defined once; no empty localization values.** vCommunity Java 0.0.0.15 installed "successfully" on 9.0.2 and 9.1.1 with 14 views and a report template missing (`view.<id>.<key>=` lines with an empty value, `cvc-minLength-valid`) and, on 9.0.2, two alerts without their conditions (`duplicate key`: symptom ids purged on that instance by earlier installs, `investigations/2026-11-14-symptom-duplicate-key-on-902.md`; the pak's duplicated symptoms are not the cause, probe T2). `_generate_view_content_properties` and `_generate_dashboard_resources_properties` write no entry for an empty text, escape keys and values (non-ASCII as `\uXXXX`) and read every entry back; `plan_alert_content_files` writes each bundled symptom once, in the file of the alerts that reference it (alerts sharing a symptom share a file; a recommendation shared across files is copied, identical), leaving `content/symptomdefs/` for unreferenced symptoms (the vendor shape; factory policy). `_write_outer_pak` ends with the content gate (`vcfcf_core/packaging/pak_content.py`), validate-sdk runs it on a content-only render (render warnings still shown), and `install` counts views, reports, symptoms (list endpoint) and alerts (`post_install_content.py`, `--skip-content-check`). The kit ships `pak_content.py` and `java_properties.py` (flat copies of the core modules); the duplicate `_IMPORT_REWRITES` keys for `alerts_loader.py` and `symptoms_loader.py` are merged, so their `rendered_id_collisions` rewrites apply. Evidence: `investigations/2026-11-14-pak-content-silent-drops.md`. **Versioning:** `BUILDKIT_VERSION` 1.0.29, the same unreleased kit as the rows below. Factory zips: no template-version bump (no file of the template-version list changed; `alerts/render.py` and `dashboards/render.py` are untouched). **Adapter adoption:** rebuild vcommunity-java for the localization fix. synology, unifi and vsanperf: rebuild only after the live upgrade list in §Pak content gate and content layout is green; no source change. |
| 2026-11-13 | **Buildkit 1.0.29: `section_fallback: omit` on bundled dashboards; `build-sdk --sections`.** A bundled dashboard that sets `section_fallback: omit` ships without its Section widgets (rows closed up) while the oldest supported line (`_oldest_supported_line()`, 8.18.7) is below 9.1.1, the first build proven to import Section, and with them once the line rises; each omission prints `build-sdk: SECTIONS OMITTED: dashboard '<name>': <n> Section widget(s) left out (section_fallback: omit): <reason>` (`validate-sdk` the same). A Section dashboard without the key still fails the build below the floor, and the error now names the key. `build-sdk --sections auto|ship|omit` (kit and factory CLI) forces a variant on a dev build (`ship` leaves Section out of the floor gate and prints `SECTIONS KEPT BELOW FLOOR`); with `--release` anything but `auto` is refused. New kit rewrite rule for `sdk_builder`'s `from vcfcf_dashboards.loader import apply_section_fallback`. Reference: `wire-formats/dashboard_fidelity_wire_format.md` §Section fallback. **Versioning:** ships in 1.0.29 (`BUILDKIT_VERSION` already 1.0.29 and not tagged; not bumped again). Published kits (1.0.27 and earlier) have neither this nor the Section build gate of 2026-11-12: they warn and ship the Sections, which 8.18.7 and 9.0.x lose with the dashboard's directory. **Adapter adoption:** a pak with Section dashboards (the vCommunity Java port) adds the key to each and builds on 1.0.29 or later; no registered pak bundles a Section dashboard today. |
| 2026-11-12 | **Buildkit 1.0.29: stitcher `post`, `pushEvents`, numeric properties; icon hints; key differential.** `SuiteApiStitchClient` and `SuiteApiStitcher` gain `post(path, jsonBody)` and `post(path, jsonBody, maxResponseBytes)` (read-style query paths only, checked against an allowlist before any request; response read whole up to 8 MiB by default, else `ResponseTooLargeException`; `get`'s error contract), `pushEvents` (with the new `SuiteApiEvent`; `NOTIFICATION` refused; a cancel time of 0 or less is unset) and `pushTypedPropertiesBatch` / `pushTypedBatch` (numeric property values as `data`, every number a double, integers beyond 2^53 dropped and counted); contract and evidence in "Stitcher reads, events and numeric properties". Internals: the batch code's `boolean stats` became a package-private `Kind` enum; the string pushes keep their String-only serializer, pinned by golden bodies captured from `origin/main` (`SuiteApiStitchBatchTest`). Icon library: `content_library`, `library_item`, `vm_template` (`knowledge/context/mpb/mp_icon_library.md`). New read-only CLI `python3 -m vcfcf_common keydiff` compares two instances or snapshots (GETs plus each live side's token acquire and release; per-request timeout; exit 4 when nothing was compared, 5 when some objects were not, 6 on an internal error; numbers and tolerances compare exactly in `Decimal`, rounding trapped); see `vcfcf_common/keydiff.py`. Review: `reviews/framework/stitch-post-events-numeric-keydiff-2026-11-12.md`, every finding fixed. **Versioning:** ships in 1.0.29 (`BUILDKIT_VERSION` already 1.0.29 from the stock-id guard; not bumped again). **Adapter adoption:** additive; no pak changes until it calls the new methods. |
| 2026-11-12 | **Buildkit 1.0.29: the factory content-name prefix is `[VCF CF] ` (was `[VCF Content Factory] `), with a pak transition rule.** The kit ships `naming.py` (the factory's `vcfcf_core/naming.py`, the one definition of the prefix). For a `factory_prefixed` pak (declared or default), validate-sdk and build-sdk accept a pak whose prefixed names are all in the old spelling with one warning naming `python3 -m vcfcf_common migrate-prefix <pak dir>`, reject the two spellings mixed in one pak (an error per old-spelled name), and pass a pak in the new spelling silently; `unprefixed` paks reject either spelling. A factory-prefixed dashboard name over 50 characters is a build error. Ids derived from names, the in-pak paths (`content/dashboards/<dir>/`, `content/reports/<dir>/`, the supermetrics, symptomdefs and alertdefs file names) and the `dashboards.properties` Summary binding key are computed from the old spelling (`id_basis_name`), so they do not change. Reference: §Bundled content naming and `authoring/prefix_migration.md`. **Versioning:** `BUILDKIT_VERSION` 1.0.29, the same kit as the stock-id guard below. **Adapter adoption:** none required during the transition (old-spelled paks build with a warning); a migrated pak's display names and localization strings change. |
| 2026-11-12 | **Buildkit 1.0.29: validate-sdk and build-sdk refuse bundled content under VCF Operations stock ids (factory #345).** The kit ships `stock_ids.py` (the factory's `vcfcf_core/stock_ids/guard.py`, byte for byte) and `stock_ids_baseline.json`; build-sdk checks the bundled content before the compile and every definition in the built pak after it (a `--release` build deletes a failing pak). Fail closed: no baseline, or a pak member the scanner cannot read, fails the build. The pass line names what was compared and the types the baseline has no ids for (super metrics, recommendations). New `python3 -m sdk_buildkit stock-id-check` (exit 0 clean, 2 stock ids, 1 cannot check). Escape hatch: adapter.yaml `stock_id_allowlist`. Reference: §Stock content id guard and `stock_id_guard.md`. **Versioning:** `BUILDKIT_VERSION` 1.0.29. **Adapter adoption:** none for a pak whose content carries no stock id (all six registered paks pass); the guard changes no pak bytes. Repos on the floating `sdk-buildkit-v1` tag get the guard on their next CI run; exact-pinned repos bump their pin to get it. |
| 2026-11-11 | **Buildkit 1.0.28: the pak-root `resources.properties` writes `VENDOR=` as raw UTF-8, like `DISPLAY_NAME=` and `DESCRIPTION=`.** The file's reader is the pak manager's Python `configparser` on UTF-8 text (byte-identical `vc_ops_resource_bundle.py` on all three lab lines), which knows no `\uXXXX`; 1.0.26 and 1.0.27 wrote a non-ASCII vendor as `\uXXXX`, which that reader would show literally. Name and description were already right, so the `§` in the Synology description stays as it is. Evidence and consequences: "Who reads the pak-root `resources.properties`". `_prop_value_escape` removed (its only caller). Other properties writers unchanged (Java readers). Pak bytes change only for a non-ASCII `vendor`; no registered adapter sets `vendor`, so no registered pak changes. **Versioning:** `BUILDKIT_VERSION` 1.0.28. **Adapter adoption:** none. |
| 2026-11-11 | **Buildkit 1.0.28: Test Connection no longer shadows a pak's `conf/logging.properties` (factory #322).** `VcfCfAdapter.raiseToInfo` skips `setLevel(INFO)` when the pak's own file governs the name (the file has a key covering the name that is loaded, an `AdapterLoggerConfig` of exactly that key, or that the SDK will load, the root governing it; an entry from another pak's file does not count, review N1), so a Test Connection no longer leaves an exact-name INFO entry that overrode an operator's DEBUG and copied instance lines into `collector.log` for later accounts. Unchanged: instance loggers, paks without the file, names outside it, and all of 8.18.7 (no `AdapterLoggerConfig`, file never read). Reflection only, no new compile-time dependency; compiles on the 9.0.2 and 8.18.7 jars and passes the compat legs. The file's keys are parsed once per adapter class and file version and the reflective handles looked up once per log4j class loader (review N2). Framework jar members that change: `com/vcfcf/adapter/VcfCfAdapter.class` (the change), the new nested classes `VcfCfAdapter$Log4jHandles` and `$PakKeys`, `VcfCfAdapter$CycleOutcome`, `$Enumerated` and `$VanishEntry` (declared below the new code, so only their line-number tables differ), and `META-INF/MANIFEST.MF` (version, commit, and the #343 `X-Vcfcf-Sdk-Sha256`); every other pak member is byte-identical (verified on compliance, synology, template, unifi, vsanperf before the review fixes, on template and unifi after). Details and harness: §Logging, "Test Connection no longer shadows the pak's entry". **Versioning:** `BUILDKIT_VERSION` 1.0.28. **Adapter adoption:** rebuild on kit 1.0.28; no source change. Test Connection INFO under the pak's entry was already not logged since 1.0.25. |
| 2026-11-11 | **Buildkit 1.0.28: release builds accept only known SDK jars; hand builds warn (factory #343).** A release build (`build-sdk --release`, or any run with `--require-sdk-compat` / `VCFCF_SDK_COMPAT_REQUIRED=1`) requires the primary jar to be a known 9.0 line jar and every compat jar a known jar, no override (`SdkJarRejected`, a validate-sdk error, exit 3 from `build-framework.sh` and `run_stitch_tests.sh`); a hand build prints one boxed warning and builds, validate-sdk warns and exits 0. Before, any file passed as the primary jar was compiled against and shipped, with only a SKIPPED notice on the 9.0 leg. Rule, shell scripts, test seam and the "Adding an SDK jar" checklist: "Known jars only in a release build" under "SDK jar by platform version". Review fixes (`reviews/framework/managementpacks-sdk-known-jars-343-322-2026-11-11.md`): the shell scripts read the switches as Python does (whitespace stripped, so `"1 "` is a release run, W1), and the framework jar manifest records the compile jar's sha256 (`X-Vcfcf-Sdk-Sha256`), so a release build never reuses a framework jar a hand build compiled against another jar (W2). Pak bytes: the one added manifest line in `lib/vcfcf-adapter-base.jar!/META-INF/MANIFEST.MF`, a member 1.0.28 already changes; nothing else (verified on template and unifi). **Versioning:** `BUILDKIT_VERSION` 1.0.28. **Adapter adoption:** none for a pak built from the known jars; a pak repo whose release workflow passes another jar now fails its tag build. |
| 2026-11-11 | **Buildkit 1.0.27: SDK jars named `vrops-adapters-sdk-<version>.<build>.jar`; the 9.0 line knows the 9.0.2.0200 jar; `version.txt` says what the pak was compiled against; javac-too-old stops plainly.** Owner decision 2026-11-11 ("no need to maintain byte-identical. I'd rather it be clear"): `-2.2` became `-9.0.2.0.25137845`, `-8.18.7` became `-8.18.7.25423534`, `-9.1.1.0100` became `-9.1.1.0100.25795063` (same bytes; private sdk-runtime repo PR 10). `_SDK_COMPAT_LINES` now lists known jars per line (`_KnownSdkJar`: name, `<version>.<build>`, platform, sha256, former names); the 9.0 line has two, 9.0.2.0 GA and the 9.0.2.0200 rebuild (`a8e9ebbdc8c6`, the jar on today's patched devel), so either covers the 9.0 leg. Former names are recognised wherever a jar is looked up by name (`adapter_runtime/`, `build-framework.sh`, `run_stitch_tests.sh`) with one INFO line, and a former-name compat jar is never a primary candidate; a jar given by path keeps any name. `conf/version.txt` `Adapter-Version-Ref` was parsed from the `adapter_runtime/` jar's file name (`2.2` in factory builds, `N/A` in kit/CI builds, which pass `VCFCF_SDK_JAR`); it is now the compile jar's `<version>.<build>` by sha256 (`9.0.2.0.25137845`), else a `<version>.<build>` file name, else `unknown`. `Core-Version-Ref` is unchanged (aria-ops-core's file name, default `8.0.0`). Only `conf/version.txt` changes in a built pak (vsanperf on main vs this branch, every leaf compared; five SDK jar placements on the branch, old name, new name, appliance name, `VCFCF_SDK_JAR` old and new, give identical leaves). The primary compile, the framework compile and `build-framework.sh` compare javac's major with the jar's class-file major first, and the compat-leg skip names the jar's platform and Java; the 9.0 SKIPPED hint says what is wrong when `VCFCF_SDK_JAR` is another line's or an unknown jar. Messages give the real path (`/usr/lib/vmware-vcops/common/lib/vrops-adapters-sdk.jar`), drop the nonexistent `common-lib` and `suite-api` paths and "any 9.x instance", and say JDK 17+ (not 11+) for the 9.0.2 jar. Java comment edits only; framework class bytes unchanged. Review (`knowledge/context/reviews/framework/managementpacks-sdk-jar-names-2026-11-11.md`) follow-ups: a known non-9.0 jar as the primary jar on a javac too old for it is named the wrong jar, with the 9.0.2 jars to use, not told to upgrade the JDK (Python, and `build-framework.sh`, which now decides the line by sha256 from its own `KNOWN_SDK_JARS` table, test-tied to `_SDK_COMPAT_LINES`); the former-name INFO line appears only when the bytes are that jar's; the PROVENANCE tie test reads the compile-targets table and the former-name table separately. **Versioning:** `BUILDKIT_VERSION` stays `1.0.27` (unreleased). **Adapter adoption:** no source change; a rebuild stamps the new `Adapter-Version-Ref`. Pinned CI and adapter repos with old-named jars keep working. |
| 2026-11-11 | **Buildkit 1.0.27: overview pages HTML-escape `name` and `description` (factory #338).** They were interpolated raw into both `overview.packed` pages, so `&`, `<` and `>` broke the markup and a description could inject tags. Now `_html_text`, as for vendor (#336): quotes become `&quot;`/`&#x27;`, non-ASCII `&#N;`. With plain ASCII and none of `&<>"'`, the two HTML pages inside `overview.packed` are byte-identical to 1.0.26, while the `overview.packed` zip itself differs on every build, before and after, because each entry carries the build time (guard `tests/managementpacks/test_sdk_overview_escape.py`). Factory paks whose page members change, same text: compliance (`"`, `'`), vsanperf (`"`, `'`), unifi (`>` in `vmnic->port`), synology (`§`); template unchanged. Review W1 (`reviews/framework/managementpacks-sdk-overview-escape-338-2026-11-11.md`): `name` and `description` now carry the `vendor` rejected-character rule (C0 but LF/CRLF/tab in a description, C1, U+2028/9, bidi controls, lone surrogates), and `name` is stripped; no factory pak is newly rejected. **Versioning:** `BUILDKIT_VERSION` 1.0.27; push `sdk-buildkit-v1.0.27` after merge to release. |
| 2026-11-11 | **Buildkit 1.0.26: a pak sets its own vendor, contact and EULA (factory #336).** build-sdk stamped `VCF Content Factory` as every pak's vendor and the factory MIT `LICENSE` as its `eula.txt`, so a third-party pak built with the kit (seen: kit 1.0.24) presented as ours. Optional adapter.yaml `vendor`, `vendor_contact`, `eula_file`; sinks, escaping, validation and the `lib/vcfcf-adapter-base-LICENSE.txt` notice in "Pak vendor, contact and EULA" above. Flat keys, like `content_naming`, because the issue names `vendor` as the name itself. No keys: byte-identical paks (unifi built before and after, every member equal; five factory paks' manifest, properties, overview and eula members equal). `vcfcf-adapter-base.jar` and its manifest unchanged. Framework review (`reviews/framework/managementpacks-sdk-pak-attribution-336-2026-11-11.md`) fixes: lone surrogates, C1, U+2028/9 and bidi controls rejected in `vendor`/`vendor_contact`; BOM-only, NUL and no-printable EULAs rejected; the EULA is read once at load and a leading BOM dropped; a missing `LICENSE` fails the notice and kit assembly (no placeholder). **Versioning:** `BUILDKIT_VERSION` 1.0.26; after merge push `sdk-buildkit-v1.0.26` (`publish-buildkit.yml` is tag-driven; merge alone releases nothing). **Adapter adoption:** none needed for factory paks; a third-party pak adds the keys and pins the new kit. The `vcf-content-factory-sdk-template` repo should show the keys. |
| 2026-11-07 | **Pak install: the account watch was never cross-profile; the `[2/6]` line now names the host (issues #315, #311).** Both reports came from parallel installs on devel, devel_8_18 and devel_9_1 whose output was redirected to one shared `install.log`, so each run's reader saw another instance's lines; `install_pak` hands the watch the host/user from its own `_resolve_credentials(profile=...)`, pinned by tests on the real resolver with two profiles. Give each parallel install its own log file. Factory-only, no `BUILDKIT_VERSION` change. **Adapter adoption:** none. |
| 2026-11-07 | **docs-gen renders a stitch-only pak's push targets: optional adapter.yaml `stitch_targets` (factory #310, vsanperf build 4 review W2).** A pak whose only kinds are its adapter instance (and a collector) and whose keys are pushed onto another adapter's objects through the Suite API rendered "Resource kinds: 0/1" and an empty diagram: describe.xml cannot declare keys on another adapter's kinds, and `cross_mp_edges` covers relationship edges only. Schema (`sdk_project._parse_stitch_targets`, `StitchTargetInfo`): a list of mappings with `adapter_kind` (e.g. `VMWARE`), `resource_kind` (e.g. `HostSystem`), `identity` (free text, how the pak matches the target object), `key_groups` (non-empty list of key-group prefixes, e.g. `vSAN Perf|DOM Owner|*`, no duplicates), all required, and optional `instanced_by` (free text). Rejected, by validate-sdk (`adapter.yaml validation error: ...`) and docs-gen alike: not a list, a non-mapping entry, an unknown key, a missing or blank required field, an empty or duplicate key group, the pak's own `adapter_kind`, the same adapter/resource kind pair twice (one entry per target), a `<`, `>`, `|`, backtick or control character in `adapter_kind` or `resource_kind` (interior spaces allowed: `VMwareAdapter Instance`). `identity` and `instanced_by` are plain text; their markdown metacharacters are escaped. Rendered: a `## Metrics Pushed Onto` section (one `### <Kind> (<ADAPTER>)` heading per target, Matched on / Instanced by lines, a key-group table) in docs/README.md (between the diagram and Quick Reference, plus a `Metrics pushed onto:` quick-reference line), docs/inventory-tree.md (after Cross-MP Relationships) and the docs/overview.md scaffold (before Cross-Adapter Notes; scaffold-only, so an existing overview.md is not rewritten). The SVG and Excalidraw diagrams draw, right of the pak's own tree, the adapter instance with a dashed orthogonal edge labelled "pushes keys" to one dashed external node per target (title = resource kind, then `<ADAPTER> (external)` and the key groups). Documentation only: the pak, `content_foreign_adapter_kinds` checks and pak bytes are unchanged. No stanza, no change: guard `tests/managementpacks/test_docs_gen_stitch_targets.py` compares two fixtures against docsets captured before the change (`tests/fixtures/sdk_adapters/docs_gen_baseline/`), and the five factory paks with adapter.yaml regenerated byte-identical. **Versioning:** the kit ships `docs_gen.py` and `sdk_project.py`, but `BUILDKIT_VERSION` is not bumped here. A pak pinned to kit 1.0.24 or older accepts any `stitch_targets`, malformed included, without an error (adapter.yaml top-level keys are not closed), and its CI docs omit the section: pak CI checks and renders the stanza only once the pak pins a kit that contains this change. A factory-side `validate-sdk` / `build-sdk` checks it now. |
| 2026-11-07 | **Buildkit 1.0.25: every Tier 2 pak ships `conf/logging.properties` (factory #313).** §Logging: the per-instance appender's level comes from the entry covering the bare logger name at first lookup; with no pak file the only writer was Test Connection's `setLevel` side effect, so names never looked up there (compliance `ComplianceStitcher`, vsanperf `CycleEngine`) lost their INFO, and the Test-Connection entries copied instance lines into `collector.log`. build-sdk now writes `<adapter_kind>/conf/logging.properties` with `<entry_class package>=INFO` (vendor shape), tunable by an optional adapter.yaml `logging:` stanza (`generate`, `level`, `loggers`); an adapter-source `conf/logging.properties` ships verbatim instead. No framework Java change: a `componentLogger` pre-raise cannot see a properties entry through the SDK API and would shadow it. Replaces the "where the package-scoped entry comes from is not established" paragraph. Read by the SDK 2.2 (9.0) and 9.1.1 logger factory only; inert on 8.18.7, whose factory never loads the file. **Behavior change:** with the package entry loaded, Test Connection INFO no longer reaches `collector.log` (there is no instance log then; WARN and ERROR still do), so Test Connection diagnostics that must be visible go in the result message or at WARN (compliance's `logInfo("Test OK ...")`, `ComplianceAdapter.java` ~382 and ~426, now vanishes). **Limit:** Test Connection's unchanged `raiseToInfo` still adds exact-name INFO entries for the names it looks up, which shadow a stanza DEBUG for those names and copy their lines into `collector.log` until the next log4j reload or collector restart; helpers never looked up in Test Connection keep the file's level. Adapter-base follow-up: #322. **Versioning:** `BUILDKIT_VERSION` 1.0.25 (it also carries #321's `stitch_targets`, which shipped without a bump); after merge push `sdk-buildkit-v1.0.25`. Nothing in the factory release path keys on `BUILDKIT_VERSION`: `publish-buildkit.yml` is tag-driven, and the constant only sets the factory-mode kit version and the framework jar `Implementation-Version`. **Adapter adoption:** each pak repo bumps `BUILDKIT_TAG` in `build-pak-on-tag.yml` and its committed `ci/sdk-buildkit.SHA256SUMS`, then cuts a build; no adapter source change. Compliance (`ComplianceStitcher`) and vsanperf (`CycleEngine`) benefit at once; synology and unifi pick it up on their next build. |
| 2026-10-28 | **Buildkit 1.0.24: batch Suite API pushes on the stitch facade (compliance#17).** `SuiteApiStitchClient` and `SuiteApiStitcher` gain `pushPropertiesBatch`, `pushStatsBatch` (each with a default-cap and a `maxResources, maxBytes` overload) and `pushBatch` (properties, then stats), returning the new `SuiteApiBatchResult` (sent, batchesOk, batchesFailed, fellBack, skipped, dropped, stopped; `isClean()` false on any skip, drop, failure or stop). Endpoints `POST /api/resources/properties` and `/api/resources/stats`, never the `/adapterkinds/{kind}` variants; `disableAnalyticsProcessing` is never sent (default false, so alerts still evaluate). Bodies: stats `{"resource-stat-content":[{"id",...,"stat-contents":[...]}]}`, properties `{"values":[{"resourceId",...,"property-contents":{"property-content":[...]}}]}`; the per-id builders share the item serializer, output unchanged. Evidence: wire shape from spec + vendor examples; both batches proven landing live on 8.18.7, 9.0.2 and 9.1.1 (properties with a changed value). Chunked by count and UTF-8 bytes (defaults 100 and 1,000,000), serialized and sent one chunk at a time, an oversized resource goes alone; ids checked with `isUuid`, normalized and merged; null keys, null values and non-finite stats dropped and counted. `jsonStr` now escapes every char below U+0020 as `\u00XX` (per-id bodies too). Failure: token fetched before each request, a token failure stops the call with nothing more sent; single 401 re-acquire kept; a 4xx other than 401/429 gets one WARN (count, first three ids) and a per-id re-send of that chunk; 5xx, 429, a persistent 401 or no HTTP status gets one WARN and stops the call (rest counted skipped, `pushBatch` skips stats); the per-id fallback stops on the same conditions. Batch read timeout 120 s (connect stays 30 s). A 2xx is "accepted", not "landed": unknown ids are dropped silently (live test 3), so stale ids belong to the `ForeignResourceResolver` refresh. Evidence: `knowledge/context/api-surface/suite_api_batch_push.md`. Review: `knowledge/context/reviews/framework/adapter-framework-batch-push-2026-10-28.md`. Guards: `adapter_framework/test/com/vcfcf/adapter/stitch/SuiteApiStitchBatchTest.java`, runnable with the other stitch suites by `adapter_framework/run_stitch_tests.sh`. **Versioning:** `BUILDKIT_VERSION` 1.0.24. **Adapter adoption:** opt-in; no pak changes until it calls the batch methods. Compliance adoption is a separate build. |
| 2026-10-28 | **docs-gen reads the `/recursive`, `/preferred` and `::~child` ResourcePath modifiers (UniFi build 18 review W4).** A `/recursive` level adds the kind's self-edge, so the generated tree, diagram and Parent(s) column show Switch > Switch and AP > AP; `/preferred` and `/skip` (meaning unconfirmed, PR #290) are stripped; foreign levels are keyed `ADAPTER::Kind` and labelled `Kind (ADAPTER)`; `*` levels are a wildcard pseudo-kind; unreachable cycles warn and still render. Every further parent of a kind gets a `*(see above)*` tree line, and same-row and upward diagram edges are routed through lanes between rows instead of a flat line through the row. `::~child` now makes that kind the parent, and top-level nodes are ordered own roots (describe.xml order) then foreign roots (sorted) instead of by set iteration. Synology docs change on the next build: Datastore moves from under the iSCSI LUN to a top-level foreign root `Datastore (VMWARE)` with *(see above)* lines for the iSCSI LUN and NFS Export, the LUN and NFS Export Parent(s) gain `Datastore (VMWARE)`, the tree gains Storage Pool > Disk *(see above)*, and the diagram routes SSD Cache > Disk; compliance has no traversal spec and does not change. See "Generated docset" above. **Versioning:** `BUILDKIT_VERSION` not bumped here; paks get the fix with the next buildkit tag. |
| 2026-10-28 | **Buildkit 1.0.23: `metric_dynamic` symptoms render as content-import `type="dtmetric"` with `above`/`below`/`abnormal`, not `type="metric" operator="DT_ABOVE"`.** `vcfcf_core/alerts/render.py::_add_condition_element` used the REST spelling in content XML; the importer rejects it (`Invalid operator:dt_above`, 8.18 and 9.1) and drops the symptom, every other symptom in the same alertdefs file, and every alert referencing them, while the pak install reports success (Synology 0.0.0.35). The renderer is shared by factory content zips (`vcfcf_core/packaging/assembly.py`) and SDK pak `content/symptomdefs/` and `content/alertdefs/` (`sdk_builder.py`, the kit's `alerts_render.py` copy). REST (`CONDITION_DT` / `DT_<direction>`) is unchanged. The symptom loader now rejects `metric_dynamic` on a `Super Metric|` key: that is `dtsuper` / `CONDITION_DT_SUPER` on the two wires, which the factory emits on neither, and no content uses it. Evidence: `knowledge/context/wire-formats/symptomdef_dt_condition_import.md`. Guard: `tests/test_symptom_dt_condition_xml.py`. **Versioning:** `BUILDKIT_VERSION` 1.0.23, following the merged 1.0.22 (#287). Factory zips: `CURRENT_TEMPLATE_VERSION` 2026-10-28-2, since `AlertContent.xml` in every zip comes from this renderer (no repo zip carries a DT symptom, but a clone's would be stale). **Adapter adoption:** synology is the only pak with a `metric_dynamic` symptom (`Disk Uncorrectable Sectors Increasing`); rebuild it to land that symptom and the `Disk Failing` alert. No source change. Other paks' built bytes are unchanged. |
| 2026-10-28 | **Ambient credential: no file decrypt on a Cloud Proxy (compliance#58).** `AmbientCredential.load(AdapterConfig)`: when the explicit override is not set and the injected per-instance credential is absent, a collector whose `/usr/lib/vmware-vcops/user/conf/collector/collector.properties` has `isUnifiedCloudProxy=true`, or `httpRelayEnabled=true` where `isUnifiedCloudProxy` is absent (8.18; an explicit `false` wins, review N1) (`AmbientCredential.isCloudProxy`) gets an `IOException` naming the proxy, and no file candidate is read and `Crypt` is never called. Before, Test Connection on the 9.1 devel proxy decrypted `automationuser.properties`, and the platform `Crypt.decrypt_impl_v2` logged "pad block corrupted" at ERROR, returned null, and the login then 401'd. The file identities are dead on a proxy anyway (DEF-006). A null return from `Crypt.decrypt` is now an `IOException` naming the file, not a credential with no password. Detection evidence (six devel nodes on three lines, platform bytecode, why `remote=true` is not used): `knowledge/context/sdk/cloud_proxy_detection.md`. New `AmbientCredentialTest` cases: detection on the six nodes' property lines, and the proxy path never reaching `Crypt`; a mutation that disables the check reproduces the `Crypt` call. **Versioning:** second item of `BUILDKIT_VERSION` `1.0.22`. **Adapter adoption:** none needed. Compliance's `testSuiteApi` already logs one WARN with no stack (`getSimpleName(): getMessage()`); after a rebuild it carries the proxy message instead of the 401. Collection on a proxy is unchanged (injected credential). |
| 2026-10-28 | **Vanished objects can be marked NOT_EXISTING, opt-in per kind (unifi#20).** `VcfCfAdapter.onCollect`, for `discoverOnCollect()` adapters that override `kindsReadThisCycle()`, diffs the platform's monitoring plus stopped resources of the declared kinds against what `enumerateResources` delivered. After `notExistingMissedCycles()` consecutive complete cycles missing (default 12, cycles not time) it calls `changeResourceState(rc, NOTEXIST)` with the platform's `ResourceConfig`; see §Vanished objects. New protected hooks: `notExistingMissedCycles()`, `kindsReadThisCycle()` (default `null` = mark nothing) and `notExistingExcludedKinds()`, plus the constant `DEFAULT_NOT_EXISTING_MISSED_CYCLES`. Marked objects are not collected while missing. One is sent `START` on return only while the platform still lists it; otherwise it returns through discovery (`AdapterCache.processNotExistingResponse` drops it), with an INFO line. Tracked entries the platform no longer lists are released. New test `adapter_framework/test/.../VanishedResourceTest.java` (65 checks: same kind from two parents with one unread, the default marks nothing, eviction, no START once unlisted, kinds ignoring case). Framework review `knowledge/context/reviews/framework/adapter-framework-vanished-objects-2026-10-28.md`: B1 (opt-in), W1 to W4 and N3/N4 fixed in this round. **Versioning:** `BUILDKIT_VERSION` `1.0.22`. Open PR #281 holds 1.0.21 and must merge and publish first, so `sdk-buildkit-v1` never moves backwards. **Adapter adoption:** no pak changes behaviour until it opts in. compliance enumerates only its world and has nothing to opt in. unifi: before opting in, track `failedSites` (leave the device kinds out of the read set when any site failed) and per-device `port_table`/`radio_table_stats` gaps, and name `UniFiCamera`/`UniFiNvr` only when the Protect read succeeded. Decide whether the synthetic per-site `UniFiWirelessAggregate` goes in `notExistingExcludedKinds()`. synology: leave `SynologyNfsExport` out when `nfsProbeFailed` is non-empty, and handle the optional UPS and SSD cache the same way. On first opt-in both sweep their legacy-keyed orphans (synology pre-build-34 keys, unifi `<mac>_0` ports), marked about 12 cycles later and deleted by retention. Run the live START/re-registration check on devel before the first pak opts in. |
| 2026-10-27 | **Buildkit 1.0.21: pinnable kit release, `-proc:none` on every compile path (template#18, compliance#29, sdk-runtime#1).** Every `sdk_builder` javac command (`_compile`, the framework jar in `_ensure_framework_jar`, each `_sdk_compat_leg`) already passed `-proc:none` (since 1.0.11 / #184); the factory-only `adapter_framework/build-framework.sh` primary compile did not, and now does. Guard: `tests/managementpacks/test_javac_proc_none.py` puts a jar registering an annotation processor whose `init()` throws on each path's classpath (adapter compile, framework jar, compat leg, `build-framework.sh`) and requires the compile to succeed; a control shows the fixture fires without the flag on JDK < 23 (JDK 23+ no longer runs classpath processors by default), and static checks require one `-proc:none` per `--release` javac command in `sdk_builder.py` and in the kit's rewritten copy. The Publish sdk-buildkit workflow attaches a `SHA256SUMS` asset (sha256sum format, the tarball's line) to each versioned `sdk-buildkit-vX.Y.Z` release, so a pak repo can pin an exact kit and check it against a committed checksum; the floating `sdk-buildkit-v1` release is unchanged (tarball plus `.sha256` sidecar). **Versioning:** `BUILDKIT_VERSION` `1.0.21`; the first kit cut with `SHA256SUMS`, so it is the earliest exact version a pak repo can pin that way. **Adapter adoption:** none required; the kit's compile commands are unchanged from 1.0.20 and a built pak is identical. Pak repos that want the pin (template#18, compliance#29) switch from `sdk-buildkit-v1` to `sdk-buildkit-v1.0.21` and verify the tarball against a committed `SHA256SUMS`. The floating step moves `sdk-buildkit-v1` only when this version is the highest *published* (non-draft) `v1.Y.Z` release, not the highest tag, so a higher tag whose publish failed or was refused by the main-ancestry gate cannot freeze it (Codex review on #281). Because #283 merged first, the 1.0.21 kit cut from main also carries the bundled-content checks and the 18-22 `sub_type` rule (row below). |
| 2026-10-27 | **SDK bundled content: validate-sdk runs build-sdk's reference checks, and both check symptoms and alerts against describe.xml; alert `sub_type` must be 18-22.** `check_bundled_content` in `sdk_builder.py` is the one entry point both commands call (build-sdk before the compile; `_write_outer_pak` keeps the reference half for direct callers). Reference half: an alert naming a symptom not in `bundled_content.symptoms`, or a `[VCF Content Factory]` recommendation not in `bundled_content.recommendations`, now fails validate-sdk too (it failed only build-sdk). describe.xml half: a bundled symptom on the pak's adapter kind must name a declared ResourceKind, a condition key declared on that kind (ResourceGroup path `|` attribute key; ComputedMetric keys count as metrics; `Group:instance|attr` matches `Group|attr`), and `metric_static`/`metric_dynamic` on a metric, `property` on an `isProperty="true"` attribute. A key declared only on another kind names that kind in the error. Platform key groups need no declaration: `badge`, `System Attributes`, `Super Metric`, `OnlineCapacityAnalytics` (metrics) and `System Properties` (properties); evidence is the reference corpus and `adapter_describe_cache/MSSQL` statkeys (a non-VMware pak carrying `badge|`, `System Attributes|`, `OnlineCapacityAnalytics|`). `Capacity Analytics Generated` is the display name of `OnlineCapacityAnalytics`, not a key, and is rejected with that hint; an unknown key's error lists the allowlist. A bundled alert on the pak's kind must name a declared ResourceKind, and each symptom in a `defined_on: SELF` set must share the alert's adapter and resource kind; PARENT/CHILD/DESCENDANT/ANCESTOR sets are not kind-checked (the relation is runtime, describe.xml does not declare it). **Foreign adapter kinds:** a bundled symptom or alert on another adapter kind (stitched metrics on VMWARE HostSystem, or an alert on a built-in vSphere metric) is accepted when the pak names that kind: in the new adapter.yaml opt-in `content_foreign_adapter_kinds: [VMWARE]` (list of non-empty strings, no duplicates, not the pak's own kind; `sdk_project` validates it), in describe.xml (an `adapterKind` attribute or `adapterkind=` in a ComputedMetric expression), or as a `cross_mp_edges` `foreign_adapter_kind`. Prefer the opt-in: `cross_mp_edges` is a docs stanza and would publish a relationship that does not exist. Foreign-kind keys are not checked (they live in the other adapter's describe). Any other adapter kind is an error naming the opt-in. `sub_type` (in `vcfcf_core.alerts.loader`, so factory alerts and pak alerts alike): 18 Availability, 19 Performance, 20 Capacity, 21 Compliance, 22 Configuration, per the vendor `alertDefinitionSchema.xsd`; 19 only when the key is absent or null (was 3), an explicit 0 or non-integer fails. Guard: `tests/managementpacks/test_sdk_bundled_content_checks.py`. Built pak bytes unchanged: the checks only read. **Versioning:** the kit ships `sdk_builder.py`, `sdk_project.py` and `alerts_loader.py`, so pak CI gets these checks only from the next `BUILDKIT_VERSION` (not bumped here; #281 holds 1.0.21). **Adapter adoption:** unifi is the only pak these checks read: its 14 symptoms and 8 alerts (sub_type 18/19/20) pass. compliance, synology and template bundle no symptoms or alerts (compliance's 146 stitched VMWARE symptoms and 144 alerts live in describe.xml, outside `bundled_content`), so the checks do not read them. No pak needs `content_foreign_adapter_kinds` today. |
| 2026-10-27 | **Buildkit 1.0.20: `build-buildkit` runs with only PyYAML again.** No kit has published since 1.0.12: the sdk-buildkit-v1.0.19 tag (1.0.13 to 1.0.18 were never tagged) failed in the Publish sdk-buildkit workflow (PyYAML only, by design) with `No module named 'requests'`. Chain: `_factory_source_commit()` (added in #248, the 1.0.14 bump) imports `sdk_builder`, whose module-level `from vcfcf_supermetrics import crossref` ran `vcfcf_supermetrics/__init__`, which imported the REST client and so `requests`. `sdk_builder` now imports the resolver from `vcfcf_core.supermetrics` (the kit rewrite rule follows it), and `vcfcf_supermetrics` and `vcfcf_customgroups` resolve their clients lazily by module `__getattr__`, as `vcfcf_common` already did. Guard: `tests/managementpacks/test_buildkit_without_requests.py` runs the real `build-buildkit` CLI, the kit it produces, and every `vcfcf_*` package import in a subprocess whose `sys.meta_path` refuses `requests`. Kit contents otherwise unchanged from 1.0.19 source. **Versioning:** `BUILDKIT_VERSION` `1.0.20`; the `sdk-buildkit-v1.0.19` tag exists but its publish failed, and 1.0.13 to 1.0.18 were never tagged, so 1.0.20 is the first published kit since 1.0.12 and `sdk-buildkit-v1` jumps from 1.0.12 straight to 1.0.20, carrying every 1.0.13 to 1.0.19 change at once. **Adapter adoption:** pak repos following `sdk-buildkit-v1` get all the unpublished adoption notes above on their next build: rebuild every Tier 2 pak (needed by 1.0.14 framework logging/account status, 1.0.16 ThreadDeath removal, 1.0.18 `ManagedHttpClient` 8.18 fix, 1.0.19 #245 failed-child status); visible after the rebuild: helper log lines under the adapter class's name, ERROR for an account whose every resource fails, the framework version at configure, the 1.0.17 Test Connection certificate wording, and NO_DATA_RECEIVING for an object whose collect fails; #270: `build-sdk` / `validate-sdk` resolve `supermetric:"<name>"` view columns only against the pak's `bundled_content.supermetrics` and reject duplicate names there (no shipped pak trips it); the kit now ships `defect_gate.py` (#226), adopted per pak repo; the 9.1.1 and per-line compile legs (#211, #252) reach pak CI only when each repo's `build-pak-on-tag.yml` passes the jars. No source change is required by any of them; this row's own fix changes nothing in a built pak. |
| 2026-10-26 | **SDK builds: `supermetric:"<name>"` view columns resolve only against the pak's bundled SMs; duplicate SM names in that scope are rejected (issue #270).** Factory `build-sdk` / `validate-sdk` no longer fall back to the factory's `content/supermetrics` when a pak bundles no SMs: the scope is always `bundled_content.supermetrics` (an empty list when there are none), so a view column naming any other SM fails the build. Factory now matches the kit, which has used an empty map since M2 row 3; no fallback either way. `sm_id_map` (core, so also the kit's `sm_loader.py`) rejects two different bundled SMs sharing one display name instead of letting the last one loaded win. All seven SDK paks with an `adapter.yaml` (compliance, synology, template, unifi, vcommunity, vcommunity-os, vcommunity-vsphere) validate clean on the factory CLI and the standalone kit; no pak names an unbundled SM or bundles a duplicate name, so the emitted view XML is unchanged. **Versioning:** no `BUILDKIT_VERSION` bump (stays 1.0.19): the kit's only change is the duplicate-name rejection, which no pak trips, and an adopted kit builds byte-identical paks; a bump would ask every pak repo to re-vendor for no output change. **Adapter adoption:** none. |
| 2026-10-26 | **Pak install: the #200 Summary repair is on by default; the bind is sent in each build's request form (issues #260, #200).** 9.0.2 Build 25429562 and 8.18.6 Build 25423535 read one `dashboardAssociations` map, not the two-map form 9.1.1 reads; that was the 2026-10-24 refusal. `VCFOpsUIClient.associate_resource_kind_dashboards` sends the two-map form, then the single-map form only on the HTTP 200 error panel, and reads the Summary tab back before calling a non-`ok` answer a refusal. `python3 -m vcfcf_managementpacks install` now waits for bound dashboards (30 s polls, up to 660 s) and rebinds an unfinished Summary copy by default; `--skip-summary-rebind` or `VCFCF_SUMMARY_REBIND=0` turns it off, an unrecognised value warns and stays on. `SUMMARY REBOUND` / `NOT REBOUND` name the request form. `vcfcf_dashboards bind-summary` refuses a dashboard still building (#256, `--wait`). Not yet seen working on 9.0.2 or 8.18 (no single-map bind sent live). Factory-only, no `BUILDKIT_VERSION` change. **Adapter adoption:** none. |
| 2026-10-26 | **A failed child object is no longer refused by the SDK and dropped (issue #245).** javap of `vrops-adapters-sdk` 8.18.7, 2.2 (9.0) and 9.1.1.0100, hashes equal to PROVENANCE.md: `AdapterBase.setResourceStatus` → `isValidStatusForResource` applies `isAdapterAllowedStatus` (NONE, ERROR, DOWN, DATA_RECEIVING, NO_DATA_RECEIVING, COLLECTOR_DOWN) to the adapter instance and `isResourceAllowedStatus` (NONE, DATA_RECEIVING, NO_DATA_RECEIVING) to every other resource, identically on all three lines; `setResourceDown` / `setResourceError` on a child are refused too. `VcfCfAdapter.setStatusSafe` now maps by resource (`childStatusFor`: off-list → NO_DATA_RECEIVING; `instanceStatusFor`: off-list → ERROR; `isAdapterInstance` by id only, like the SDK), logs the ERROR/DOWN move as one INFO summary per cycle and any other refused status once per status per instance, and logs a `false` return at WARN; `reportAdapterInstanceFailure` also checks the return. A failed collect's stack trace is logged at WARN once per failure streak, one line plus a DEBUG trace while it keeps failing (review follow-up). Spec 01 and spec 19's table now mark `setResourceDown` / `setResourceError` and ERROR, DOWN and COLLECTOR_DOWN as adapter instance only. Review: `knowledge/context/reviews/framework/2026-10-26-245-child-status-mapping.md` (APPROVE, 5 NITs and two follow-ups fixed on the branch). The interrupted-child path sets NO_DATA_RECEIVING. ERROR and DOWN still count toward the #223 account-row rule. `AdapterInstanceStatusTest`'s adapter now asks the SDK's real private `isValidStatusForResource` (reflection) before recording a status, so the test runs against the jar on the classpath; new cases fail 32 ways on the 1.0.18 code and pass on this one, on all three jars (8.18.7 `--release 11` JDK 17, 2.2 JDK 17, 9.1.1.0100 `--release 25` JDK 25). Spec 19 carries a correction (its pseudocode told adapters to call `setResourceDown` on a child). **Versioning:** `BUILDKIT_VERSION` `1.0.19`. **Adapter adoption:** every Tier 2 pak needs a rebuild on 1.0.19; no source change. Visible after the rebuild: an object whose collect fails shows NO_DATA_RECEIVING instead of keeping its last status. |
| 2026-10-26 | **Pak repos vendor a generated defect gate (issue #226).** New `python3 -m vcfcf_packaging vendor-defect-gate --out PATH | --check PATH...` writes or checks the `ci/defect_gate.py` a pak repo vendors: `defects.py` behind a checksum header (source and body SHA-256), with `--require-registry` defaulted on, the only change. The generated copy self-verifies with `--verify-vendored [--against <defects.py>]`. The buildkit's `sdk_buildkit/defect_gate.py` still copies the module verbatim, so it gains the generator functions and the `--verify-vendored` flag (which exits 1 there: the kit header carries no checksums) but gates exactly as before, `--require-registry` still opt-in. See §Defect gate in pak repos. No `BUILDKIT_VERSION` bump: pak CI does not run the kit's gate, and the next kit cut carries the change. Review round (#226): under `--require-registry` (always on in the vendored copy) a malformed entry whose target cannot be confirmed refuses every pak (exit 1), where the default gate warns and passes (`unconfirmed_errors()`); pak CI runs `--verify-vendored --against` the `defects.py` fetched at the registry's commit (`--against-ref` names it in the regenerate advice); `--check` with no paths reads the live paks through the registry reader; the kit copy and a BOM get their own verify messages; `--out` into a missing directory is a clean error. **Adapter adoption:** live managed paks plus the sdk-template, per §Defect gate in pak repos, Adopting it in a pak repo: regenerate `ci/defect_gate.py`, delete `tests/ci/` and its workflow step, replace the gate step with the pinned-commit fetch and `--verify-vendored --against`, rewrite the workflow comment block. |
| 2026-10-24 | **Compile matrix: one leg per supported line at its own Java, the 8.18.7 leg, several compat jars, `--release 11` for what ships (issue #252, RULE-019).** The shipped compile (framework and adapter, `build-framework.sh` primary) uses `javac --release 11` instead of `-source 11 -target 11`, so a Java 12+ library call fails the build instead of throwing `NoSuchMethodError` on the 8.18 collector (OpenJDK 11). It found one: `ManagedHttpClient`'s DNS round-robin retry copied the request with `HttpRequest.newBuilder(HttpRequest, BiPredicate)` (Java 16); it now copies field by field with Java 11 API in the package-private `ManagedHttpClient.copyWithUri` (method, body publisher, headers, timeout, version, expect-continue; the JDK's restricted headers Host, Connection, Content-Length, Expect and Upgrade are skipped, since the client derives them), covered by `adapter_framework/test/.../http/ManagedHttpClientCopyTest.java`, which `tests/managementpacks/test_managed_http_client_copy.py` compiles with `--release 11` and runs. That was the only call site `--release 11` flagged across the framework and the compliance, unifi and synology sources. Then the same main source (never tests) compiles once per supported line, nothing kept: 8.18.7 (`vrops-adapters-sdk-8.18.7.jar`, `--release 11`), 9.0 (the 2.2 jar again, `--release 17`) and 9.1.1.0100 (`--release 25`). Each leg's `--release` is its line's collector Java, read from the jar's class files, so each line's own class library is checked (a Java 17 or 25 removal, and `[removal]` warnings such as `ThreadDeath` on the 25 leg), on a JDK at least that new found per leg. A supplied jar is matched to its line by sha256 (`_SDK_COMPAT_LINES`, equal to `adapter_runtime/PROVENANCE.md`, test-checked). Every line is expected: one no supplied jar covers prints the SKIPPED box and fails a `--require-sdk-compat` run, unless `VCFCF_SDK_COMPAT_LEGS` (comma list of `8.18.7`, `9.0`, `9.1.1.0100`) narrows the set. Every leg runs after one fails; a missing symbol owned by `java.*`, `javax.*` or `jdk.*` is reported as not in the Java N class library, anything else against the jar. `--sdk-compat-jar` repeats (factory CLI and the kit), `VCFCF_SDK_COMPAT_JARS` is its env form, the one-jar `VCFCF_SDK_COMPAT_JAR` still works, all add up. The one-primary-SDK-jar check stays. `build-framework.sh` runs the legs whenever python3 can import the package (the 2.2 jar is the 9.0 leg) and still builds without python3, skipping them loudly. Factory CI `sdk-compat` has three rows (8.18.7 on JDK 17, 9.0 on JDK 17, 9.1.1.0100 on JDK 25), each fetching its jar from the private sdk-runtime repo (all three are there; `SDK_RUNTIME_SSH_KEY` is set), checking its hash against PROVENANCE.md, and running required with `VCFCF_SDK_COMPAT_LEGS` set to its own line. Measured 2026-10-24: compliance with all three legs required passes (JDK 17 for 8.18.7 and 9.0, Temurin 25.0.5 for 9.1.1.0100); the 25 leg shows the `ThreadDeath` `[removal]` warning; `java.rmi.activation` and `Runtime.traceInstructions` pass the 8.18.7 leg and fail the 9.0 leg as Java 17 library misses. **Versioning:** `BUILDKIT_VERSION` `1.0.18` (merge order: installer/shims branch 1.0.16, adapter-framework designs 1.0.17, this third); #242's fail-on-`[removal]` gate from 1.0.16 is carried into the per-leg code: the framework pass (`fail_on_removal`) fails on a `[removal]` warning on any leg, the framework + adapter pass still only prints them. **Adapter adoption:** every Tier 2 pak needs a rebuild on 1.0.18 for the `ManagedHttpClient` fix to reach an 8.18 collector; the framework and all seven Java paks compile clean with `--release 11` against 2.2 and 8.18.7 (framework review measurement; this branch measured compliance, unifi and synology). Pak CI gets the per-line legs when each pak repo's `build-pak-on-tag.yml` passes the jars (the #250 pattern, template first). |
| 2026-10-24 | **Adapter framework designs: certificate names, Test Connection text, cycle start, connect timeout (issues #185, #206, #205, #221, #222).** Opt-in certificate name checking (#185, #206): new `com.vcfcf.adapter.http.CertificateNames` (ported from compliance `VCenterCertificates`, builds 93 and 94: `nameCheckingContext`, `strictHostnameVerifier`, `secure`, `isNameMismatch`, `expectedHost`, `nameMatches`), `VcfCfAdapter.getPlatformSslContext(String dialledHost)` and `HttpClientBuilder.platformSsl(adapter, dialledHost)`; the platform chain check runs first, unchanged, then a SAN/CN match against the dialled host during the handshake, fail closed on no host; the no-argument forms and the Suite API hop (`openPlatformConnection`, trust-all and ignore-hostname, the loopback exemption) are unchanged. The stale 2026-06-30 claim that `openPlatformConnection` sets a peer-gated strict verifier is marked superseded. Test Connection text (#205): neutral default pointing at the accept dialog and at entering the host by the name on its certificate, naming Allow Insecure SSL only when `describesAllowInsecure(config)` finds the identifier in the pak's describe; a certificate name failure (`CertificateNames.isNameMismatch`, or the no-usable-host refusal `isNoUsableHost`) gets name-specific default text (`certificateNameFailureMessage`: the certificate does not name <host>, enter the host by a name on the certificate) and also goes through the hook (framework review B1); new protected hook `certificateFailureMessage(Throwable, ResourceConfig, String)`; every pak-hook wrapper rethrows a `VirtualMachineError` or a thread kill (`isThreadKill`, matched by class name as in #242; no framework code names the type) and restores an interrupt. Cycle start (#221): protected `onCycleStart()`, default no-op, once at the top of `onCollect` before `needsRediscovery` and discovery, anything but a fatal error logged and the cycle continues; `needsRediscovery` is pinned at exactly once per cycle. Connect timeout (#222): `HttpClientBuilder.connectTimeout(Duration)`, default the `timeout` value, non-positive rejected; `timeout` stays the per-request read budget. New tests `CertificateNamesTest` (235 checks, real wrong-name HTTPS handshakes, and Validate Connection driven through `onTest` against a wrong-name server) and `HttpClientBuilderTest`; `CertificateReviewTest` and `AdapterInstanceStatusTest` extended. **Versioning:** `BUILDKIT_VERSION` bumped to `1.0.17`; reaches paks once `sdk-buildkit-v1.0.17` is tagged and `sdk-buildkit-v1` moves to it. **Adapter adoption:** every change is opt-in or a no-op default, so a rebuild on 1.0.17 changes nothing a pak does except the Test Connection wording for an untrusted certificate (no Allow Insecure advice where the describe has no such field). Compliance can replace `VCenterCertificates.nameChecking` with `getPlatformSslContext(host)` and then drop its rethrow-without-cause workaround in favour of `certificateFailureMessage` (its wrong-name failures reach the hook with `CertificateNames.isNameMismatch` true); unifi and synology opt in to name checking with `platformSsl(this, host)` and move their cycle-start marker from `needsRediscovery` to `onCycleStart()`; synology can set `connectTimeout`. None of this is applied by this change. |
| 2026-10-24 | **Pak install: post-install dashboard checks (issues #244, #200).** `python3 -m vcfcf_managementpacks install` (with the default wait) now checks that each dashboard the pak ships finished building, by the pak's own dashboard ids over `getDashboardList` (a `CUSTOM` dashboard export does not carry pak dashboards), and prints the same `MATERIALIZATION` lines as `vcfcf_dashboards sync`; STALLED exits 3 (installed, post-install check failed), distinct from 1. For each `dashboards.properties` binding it reads the server's Summary copy and prints `SUMMARY OK` / `SUMMARY INCOMPLETE <kind> <copy id> (<n> of <m> widgets loading)` as information. The #200 repair (wait for the source, then bind again) is opt-in (on by default since 2026-10-26, row above), `--summary-rebind` or `VCFCF_SUMMARY_REBIND=1`: on 2026-10-24 compliance 0.0.0.98 showed it refused by the server on 9.0.2 and 8.18.7 (generic Internal Server Error panel, nothing written, exit 3) and not needed on 9.1.1; a refused bind now quotes the HTTP status and a redacted 200-character excerpt of the answer. Cause of the refusal is open (answered 2026-10-26: issue #260, the request form). Not in the buildkit (the installer is factory-only), so no `BUILDKIT_VERSION` change. **Adapter adoption:** none; operators of 9.0.2 and 8.18.7 bind the Summary dashboard by hand after the source finishes until #200 is resolved. |
| 2026-10-24 | **The framework no longer references `java.lang.ThreadDeath` (issue #242).** `VcfCfAdapter.certificatePromptAvailable` caught `VirtualMachineError | ThreadDeath` to rethrow them; `ThreadDeath` is deprecated for removal on JDK 20+ and the 9.1.1 collectors run Java 25. The catch is now `VirtualMachineError`, plus a new `isThreadKill(Throwable)` that matches the class by the name `java.lang.ThreadDeath`: Java 17 collectors still rethrow a thread kill, the JDK 25 compile has no reference to the type, and a JDK without the class never matches (its `Thread.stop` throws `UnsupportedOperationException`). An `InterruptedException` from the pak's `certificateCheckUrls` hook now restores the thread's interrupt status before answering "no prompt". `AmbientCredential`'s javadoc names the type with `{@code}`, not `{@link}`. The compat pass gains the expectation: `check_framework_sdk_compat` (framework source only, `build-framework.sh` and factory CI) fails on any javac `[removal]` warning; the framework + adapter pass in `build-sdk` / `validate-sdk` still only prints them, so no pak is newly gated. New tests: `CertificateReviewTest` thread-kill and interrupt cases (the error is created reflectively), and in `tests/managementpacks/test_sdk_compat_target.py` the removal gate (real javac 17 with `new Integer(int)`) plus a source guard that no framework code names `ThreadDeath`. Verified locally on 2026-10-24: on JDK 17 the framework compiles and CertificateReviewTest passes 95/95 (VcfCfAdapterTest 79/79); the required compat pass (`check_framework_sdk_compat`, javac 25.0.5, the 9.1.1.0100 jar from the holding share, sha256 `79f7b123...` matching `adapter_runtime/PROVENANCE.md`) passes on this source and fails on the previous one at `VcfCfAdapter.java:2352: warning: [removal] ThreadDeath`. In CI the `sdk-compat` job still skips until issue #250 lands. **Versioning:** `BUILDKIT_VERSION` `1.0.16` (the kit carries the framework source and `sdk_builder.py`). **Adapter adoption:** a rebuild on 1.0.16 picks it up; no source change needed. |
| 2026-10-23 | **Second SDK compile target: the 9.1.1.0100 jar (issue #211).** `adapter_runtime/vrops-adapters-sdk-9.1.1.0100.jar` sits beside the 2.2 jar, which stays the shipped compile target. The jar is not committed (the public repo keeps Broadcom jars out) and not yet in the private `vcf-content-factory-sdk-runtime` repo: it is parked on the lab holding share at `/mnt/holding/vendor/vcf-ops-9.1.1.0100/extracted-jars/` (local-only); the upload to the private repo and the factory secret are issue #250, and until then the factory CI job skips. Provenance and the OVA extraction chain: `adapter_runtime/PROVENANCE.md`, the one tracked file in that gitignored directory. After the primary compile, `build_sdk_pak` and `validate_sdk_project` compile the framework source plus the adapter source against it (primary SDK jar and `vcfcf-adapter-base.jar` off that classpath; the rest unchanged), and `build-framework.sh` does the same for the framework (new `--compat-only` mode for CI, no 2.2 jar needed). Nothing from the pass ships: compliance built with and without it carries 157 byte-identical classes. Any unresolved class or member fails the build or validate, naming it. The jar's class files are Java 25, so the pass needs JDK 25+, found on PATH, `JAVA_HOME`, the `JAVA_HOME_<N>_<ARCH>` variables `actions/setup-java` exports, `/usr/lib/jvm/*` and friends, or `VCFCF_SDK_COMPAT_JAVAC`; without the jar or the JDK the pass is skipped with a boxed warning (plus a `::warning::` annotation on a `--release` build under GitHub Actions), and `VCFCF_SDK_COMPAT_REQUIRED=1` / `--require-sdk-compat` turns that into a failure. `build-framework.sh` skips in the shell when no jar is present (no python3 needed) and exits 3 when the pass could not run, 1 when it ran and failed. New flags on `build-sdk` and `validate-sdk` (factory CLI and the kit): `--sdk-compat-jar` (`VCFCF_SDK_COMPAT_JAR`) and `--require-sdk-compat`. The primary compile now takes exactly one SDK jar: any second `vrops-adapters-sdk*.jar` in `adapter_runtime/` or its `lib/`, under any name (the appliance's is plain `vrops-adapters-sdk.jar`), stops the build naming it, because on the merged classpath it would resolve classes one target lacks and hide the drift. Factory CI: new `sdk-compat (9.1.1.0100)` job (GitHub-hosted, JDK 25, hash-pinned Python deps): clones the private sdk-runtime repo with the `SDK_RUNTIME_SSH_KEY` deploy key, checks the jar's sha256 against `adapter_runtime/PROVENANCE.md`, runs the pass required; without the secret (forks, and this repo until issue #250 lands) it skips with a notice, so today it checks nothing. **Versioning:** `BUILDKIT_VERSION` `1.0.15` (1.0.13 went to the defect-gate round, PR #246, and 1.0.14 to the adapter-framework round, PR #248). **Adapter adoption:** no source change needed (the framework and all seven Java paks pass, 2026-10-23). Pak builds get the pass only after each pak repo's `build-pak-on-tag.yml` adopts the flags, JDK 25 and the jar (blocked on issue #250); until then every tagged pak release skips it, with the warning and annotation above. |
| 2026-10-23 | **Adapter framework round: logging, Suite API client, account status, version stamp (issues #192, #201, #214, #217, #223, #224, #227, #228).** `SuiteApiStitchClient` no longer logs the principal or puts it in exception messages (#227); `pushStats` / `pushProperties` failures are one WARN line per call with the trace at DEBUG, an unexpected exception class shows its trace at WARN only the first time per client and operation, and an interrupt restores the thread flag (#192); a non-2xx GET throws `SuiteApiHttpException` with the status, the `apiErrorCode` and a body excerpt, and `get(path, accept)` sets the Accept header per call (#201); `close()` / `discard()` mark the client closed so it never acquires a token again (#217). `componentLogger` raises a logger to INFO only when INFO is not enabled, so an operator's DEBUG survives repeat lookups (#224), and names a class outside the adapter's package as a child of the adapter class (`<adapter class>.SuiteApiStitcher`), so framework helper lines reach the per-instance log at the adapter's level (#228; cause read from SDK bytecode and reproduced against the real SDK logger factory, live Cloud Proxy check owed). A completed cycle in which every collected resource failed, or there was nothing to collect and discovery failed, sets the adapter instance (the account row) to ERROR or DOWN with a one-line reason (#223). `vcfcf-adapter-base.jar` carries `Implementation-Title`, `Implementation-Version` and `X-Vcfcf-Source-Commit` from both build paths (the kit gains a `SOURCE_COMMIT` file), `build-sdk` prints them and each instance logs them once at first configure (#214); new guard test against JVM-wide setters. New tests: `SuiteApiStitchClientTransportTest`, `ComponentLoggerTest`, `AdapterInstanceStatusTest` (all SKIP without log4j on the runtime classpath; add `adapter_runtime/lib/*`), `LogCapture` helper, `VcfCfAdapterTest` manifest cases, `tests/test_adapter_framework_no_jvm_wide_state.py`, stamp cases in `tests/test_sdk_builder_framework_jar.py`. Found and recorded, not changed: the framework validates child statuses against the adapter-instance list, so ERROR or DOWN on a child never reaches the platform. **Versioning:** `BUILDKIT_VERSION` `1.0.14` (1.0.13 went to the defect-gate round, PR #246); reaches paks once `sdk-buildkit-v1.0.14` is tagged and `sdk-buildkit-v1` moves to it. **Adapter adoption:** every Tier 2 pak needs a rebuild on buildkit 1.0.14; no source change is required. Visible after the rebuild: framework helper lines appear in the instance log under the adapter class's name (update any log grep that keys on `com.vcfcf.adapter.stitch`), an account whose every resource fails shows ERROR instead of Collecting, and the instance log names the framework version at configure. Optional pak follow-ups: Synology can drop its `principal=` redaction rule; compliance and vcommunity can read `SuiteApiHttpException.getApiErrorCode()` (1501) instead of treating every 400 or 404 as an absent configuration file, and use `get(path, "*/*")` for it. |
| 2026-10-23 | **The kit ships the RULE-012 defect gate (issue #226).** New `sdk_buildkit/defect_gate.py`: `src/vcfcf_packaging/defects.py` verbatim behind a generated comment header (`kit_defect_gate_source()` in `buildkit.py`), runnable as `python3 sdk_buildkit/defect_gate.py --pak <name> --registry <defects.md> [--require-registry]`, exit 0 clean, 1 unusable registry, 2 refused. It replaces the drifted fork the sdk-template vendors as `ci/defect_gate.py`: the factory module adopted that fork's fail-closed parsing (disguised, code-indented and fenced DEF headings open a malformed entry instead of bleeding fields into the previous one; fenced lines are description; nested, code-indented, blockquoted and repeated fields are malformed; comma, backtick and edge-punctuated `Affects:` are malformed and fail closed for every pak they name; trailing text after a well-formed id is tolerated, as in the fork; BOM ignored; matching case-insensitive) inside RULE-012's per-entry isolation, and `--require-registry` (required in CI, the generated header says so) restores the fork's refusal on an absent registry or one with no valid entry, for CI that fetched it on purpose. The two looser divergences from the fork are both RULE-012: without the flag an absent, empty or unreadable registry warns and passes, and a malformed entry does not block a pak it does not name. One is stricter: an edge-punctuated `Affects:` (`synology.`) refuses the pak it names, where the fork matched nothing. `tests/test_defect_gate_parity.py` runs one fixture matrix, ported from the template's `tests/ci/test_defect_gate.py`, against the module and the defect_gate.py extracted from an assembled tarball. **Versioning:** `BUILDKIT_VERSION` bumped to `1.0.13` (not yet tagged); the adapter-framework round (PR #248) took `1.0.14` and the 9.1.1 compile target (PR #251) `1.0.15`. **Adapter adoption:** none forced; pak CI keeps its vendored copy until each pak repo switches its gate step, which is a separate decision (issue #226). |
| 2026-10-23 | **Docs include, `content_naming`, SCG normalizer fix-ups by `control_id` (#171, #229, #169, #170).** `docs_gen` merges an adapter's optional `docs/_index_extra.md` into the generated index (see "Generated docset" above). `adapter.yaml` gains `content_naming` (`factory_prefixed` default, or `unprefixed`), enforced by `validate-sdk` and `build-sdk` when declared and a warning when absent (see "Bundled content naming" above). The factory SCG normalizers (`scripts/normalize_scg_v8.py`, `normalize_scg_v9.py`) share one pipeline whose scoring fix-ups are keyed by `control_id`, and `vm.virtual-hardware` is emitted in the `vmx-N or newer` minimum form for SCG 8.0 and 9.0. That floor comes from the ingested source's Baseline Suggested Value column (`vmx-21` for 8.0, `vmx-19` for 9.0, from vendor revisions 803-20260107-01 and its 9.0 counterpart); newer vendor revisions (803-20260612-01, 902-20260612-01) lower it to `vmx-17 or higher`, which arrives unchanged once the compliance repo re-ingests them. **Versioning:** `BUILDKIT_VERSION` not bumped here; the `content_naming` check reaches paks with the next buildkit tag. **Adapter adoption:** the three vCommunity paks should declare `content_naming: unprefixed`; the compliance repo regenerates its 8.0 and 9.0 canonical profiles. |
| 2026-10-18 | **FIPS Suite API transport mirrors the vendor `useClusterTruststore` (issue #215).** `openPlatformConnection` detects FIPS by `IS_FIPS` only (vendor `Constants.FIPS_MODE_ENABLED`; `-Dorg.bouncycastle.fips.approved_only` is a diagnostic, not a signal) and in FIPS mode builds the socket factory the vendor `vcops-suiteapi-client` builds for `SSLOptions(VROPS_CLUSTER)`: `$STORAGE/vcops/user/conf/ssl/secure-communications.properties`, keys under `inter_cluster.` then `default.`, `store_type`/`protocol`/`algorithm` from the file, encrypted-first passwords with the `%truststore_password%` redirect to `storePass.properties` (`.encrypted` first), `%VAR%`/`$VAR` path substitution, optional client keystore, `TLS_RSA*` filtered and every socket restricted to the configured protocols and cipher suites; hostname ignored. This replaces the stopgap that fell through to trust-all. Any unreadable or incomplete input fails the connection loud (one WARN per instance, path and key named, exception class only), never trust-all. The factory is cached per instance and rebuilt when an input file's modification time or size changes. Non-FIPS branch unchanged and reads no cluster file. New package-private `applySuiteApiTransport` (the dispatch), `applyClusterTruststoreTransport`, `resolveClusterSslOptions`, `buildClusterSocketFactory`, `ClusterSocketFactoryCache`, `RestrictedSslSocketFactory`, `isFipsModeEnabled`, `clusterSslDirectory`, `describeTransportMode`; `isFipsApprovedOnly` removed. `VcfCfAdapterTest` (69 checks) covers the dispatch both ways, resolution order, sentinels, substitution, cipher filter, protocol restriction, client keystore, the cache and every failure input, with real TLS handshakes; mutation-checked (trust-all fallback, ignored flag, `approved_only` detection, plain-first passwords, nested prefixes, no cache refresh, no socket restriction, no cipher filter all fail the suite). Vendor bytecode and jar provenance: `knowledge/context/api-surface/casa-injected-vs-raw-client.md` §3. **Versioning:** `BUILDKIT_VERSION` bumped to `1.0.12`; paks build from the floating `sdk-buildkit-v1` tag, so the fix reached paks from `sdk-buildkit-v1.0.12` (tagged 2026-10-19 at `4ce6d2b`). **Adapter adoption:** every Tier 2 pak needs a rebuild on buildkit 1.0.12. |
| 2026-10-18 | **build-sdk rejects a one-child composite SymptomSets; dashboard advisories in the kit.** `build_sdk_pak` (and so `sdk_buildkit build-sdk --release`) and `validate-sdk` now fail on any describe.xml `<SymptomSets>` with fewer than two children, naming the AlertDefinition id: VCF Operations rejects the whole describe at install and the controller rolls back (compliance build 90, issue #203). The kit ships `dashboard_widget_versions.py` for the per-widget minimum Ops version warning (issue #199), and bundled dashboards now warn on names over 50 characters (issue #198) and on a Section widget; both are warnings, printed once per dashboard. **Versioning:** `BUILDKIT_VERSION` 1.0.12. The #203 guard reaches tagged pak releases from `sdk-buildkit-v1.0.12` (tagged 2026-10-19 at `4ce6d2b`, with `sdk-buildkit-v1` moved to it). **Adapter adoption:** none needed; no shipped describe.xml trips the check. |
| 2026-10-02 | **Suite API relationship add + singleton id lookup.** `SuiteApiStitchClient` and the `SuiteApiStitcher` facade gain `addChild(String parentResourceId, String childResourceId)` and `addChildren(String parentResourceId, Collection<String> childResourceIds)` (both return `boolean` accepted), issuing the additive `POST /api/resources/{id}/relationships/children` with `{"uuids":[...]}`; no PUT/replace variant is exposed (PUT replaces the whole child list, last-writer-wins across adapter instances). Also `findSingletonResourceId(String adapterKind, String resourceKind)`: returns the one matching resource UUID, `null` with a WARN on zero, more than one, a partial result page (`pageInfo.totalCount` above the entries returned), or failure; kinds trimmed, non-UUID identifiers dropped. Neither throws into the collect cycle. Callers look the singleton up every cycle rather than caching its id (the add is asynchronous, so a POST to a deleted singleton may be accepted and dropped later, and a cache cleared only on `false` would hold the stale id forever); a `true` from `addChild` means "request accepted", not "linked". An absent or unusable `pageInfo.totalCount` is trusted as complete. Known limitation: no remove (`deleteRelationship`) is wrapped, so edges outlive a shrinking scope. `RelationshipBuilder` Javadoc cross-references the new call for parents shared across instances. New test `adapter_framework/test/.../SuiteApiStitchRelationshipTest.java` (scripted fake `HttpURLConnection` behind an `openPlatformConnection` override; transport group needs log4j-api at runtime, SKIPs without it). Driver: `knowledge/designs/sdk-adapters/compliance-environment-computed-metrics.md` Vision item 2. **Versioning:** `BUILDKIT_VERSION` stays `1.0.11` (not yet tagged), so this ships in 1.0.11 provided it merges before that tag; otherwise bump. **Adapter adoption:** additive API, no existing pak changes behaviour; compliance adopts it. |
| 2026-09-25 | **Ops-native accept-certificate flow + `allowInsecure` pulldown.** `VcfCfAdapter` gains `certificateCheckUrls(ResourceConfig)` (protected, default empty, called on an unsaved config) and overrides `getConnectionURLs(AdapterConfig)` to return it, falling back to the SDK default when empty, so a pak that does not opt in behaves exactly as before (`NOT_SUPPORTED`, no dialog). An opted-in pak makes Validate Connection show VCF Operations' "Review and accept certificate" dialog for an untrusted target; accepted certs land in the instance `CustomTrustManager` that `platformSsl(this)` already uses. `getCertificateRenewalUrls()` is deliberately not overridden (renewal protocol is VCF-only; see SSL above), so DEF-005's harmless "renewal url set is empty" log line remains. `onTest` now replaces a raw `certificate_unknown(46)` / PKIX failure with a readable message (hook consulted only after a trust failure is detected). New `parseAllowInsecure(String)`, `parseAllowInsecureLegacyNotFalse(String)`, `isAllowInsecure(ResourceConfig)`, `isAllowInsecureLegacyNotFalse(ResourceConfig)`, `ALLOW_INSECURE_IDENTIFIER`. `scaffold-sdk` now emits a framework-v2 skeleton (the old one used the removed aria-ops-core API) with the `allowInsecure` pulldown and a `certificateCheckUrls` override, and derives the class name with `removeprefix` (was `lstrip`). New test `adapter_framework/test/.../CertificateReviewTest.java`. **Versioning:** `BUILDKIT_VERSION` is not bumped here; buildkit 1.0.11 (from `fix/pipeline-hardening-round`) is tagged only after both that branch and this one are merged, so this change ships in 1.0.11. **Adapter adoption:** per-pak table under SSL above. |
| 2026-08-17 | **`insecureSslContext()` hostname-verification fix (issue #82)**: the trust-all manager in `VcfCfAdapter.insecureSslContext()` is reimplemented as `javax.net.ssl.X509ExtendedTrustManager` (no-op `Socket`/`SSLEngine` overloads added for both `checkClientTrusted`/`checkServerTrusted`) instead of the legacy `javax.net.ssl.X509TrustManager`. Root cause: JSSE silently wraps a legacy `X509TrustManager` in `sun.security.ssl.AbstractTrustManagerWrapper`, which re-applies the endpoint identity (hostname) check whenever an endpoint identification algorithm is set. `java.net.http.HttpClient` always sets one, so a user with "Allow Insecure SSL" ticked still got a hostname-mismatch failure (live report against the Synology pack). Measured: this is **not** `HttpClient`-only. It also disables hostname verification on the `HttpsURLConnection` transport, including when the caller uses the JDK's own default `HostnameVerifier` (`HttpsClient` sets an endpoint identification algorithm whenever the verifier in effect is the default one, at which point JSSE decides the outcome instead of the verifier). No non-opt-in caller reaches the changed code (every caller gates on `allowInsecure` or is the vendor-mirror Suite API hop, which already sets an all-true `HostnameVerifier` regardless). Method signature/visibility unchanged; `getPlatformSslContext()` / the TOFU path untouched. `HttpClientBuilder.allowInsecure(boolean)` javadoc corrected to say it disables both chain validation and hostname verification. `SuiteApiStitchClient` keeps `openPlatformConnection()`/`HttpsURLConnection`, not because `HttpClient` still cannot express an unconditional all-true hostname posture (it now can, after this fix), but because matching the vendor `aria-ops-core SuiteAPIClient` transport byte-for-byte remains the goal (DEF-005 "mirror BC exactly"); see the corrected class javadoc and `knowledge/lessons/suite-api-stitch-ssl-tofu-vs-java-http.md`. Regression test added (`VcfCfAdapterTest`): real TLS handshake over `HttpClient` against a hostname-mismatched cert generated fresh per run via `keytool`, asserting `insecureSslContext()` succeeds and a normal validating context fails with the specific `SSLHandshakeException`/`CertificateException` identity failure (not merely "some exception"). `vcfcf-adapter-base.jar` rebuilt. **Adapter adoption:** rebuild and re-release synology, unifi, and compliance (the three paks confirmed on the affected `HttpClient`-transport pattern); the sdk-buildkit tarball must be republished first. |
| 2026-06-10 | **`setRelationships` on foreign resource is per-adapter scoped (9.0.2 proven)**: synology build-16 devel install confirmed the wld01 iSCSI VMWARE Datastore retained all 22 VMWARE-collected children (HostSystem/VM/Pods/etc.) while gaining the SynologyIscsiLun child edge — closing synology-build-16 WARNING-1. Full-set `parentForeign`+`build()` is safe against foreign parents; no delta/labeled workaround needed. 9.1 unverified (open residual). See "setRelationships on a foreign resource" authoring contract note above and `knowledge/lessons/setrelationships-foreign-adapter-scoped.md`. |
| 2026-06-10 | **Per-adapter log file appender detaches on hot-reload**: appender re-wires after first configure cycle completes post-reload; `collector.log` is authoritative during the gap. Collector restart eliminates the gap. See Logging authoring contract note above and `knowledge/context/framework_v2_migration.md` §15. |
| 2026-06-10 | **Multi-resource collect idiom documented** (synology build 14 exemplar): per-cycle snapshot cache pattern, `synchronized currentSnapshot()` thread-safety contract, topology-anchored-on-World relationship emission, and honesty requirement for failed refresh. See `knowledge/context/framework_v2_migration.md` §18. |
| 2026-06-10 | **`componentLogger(Class)` public accessor added (task #15, shadow-logger footgun)**: `VcfCfAdapter.componentLogger(Class<?> component)` is now a `protected` method that returns a `Logger` handle wired identically to the base's own private `adapterLogger()`: same factory, same `setLevel(INFO)` discipline, same `(instanceId) className` naming that routes to the adapter instance's file appender. Adapter subclasses must never shadow `adapterLogger()` or hand-roll a logger handle via `getAdapterLoggerFactory()`. The correct pattern is `componentLogger(HelperClass.class)` in `configureAdapter()`. `SuiteApiStitcher` Javadoc examples updated to use `componentLogger`. Visibility rule and migration note documented in `knowledge/context/framework_v2_migration.md` §15. `vcfcf-adapter-base.jar` rebuilt (clean, SDK-only). **Adapter adoption for synology/unifi:** both adapters must replace any shadow `adapterLogger()` methods and all `getAdapterLoggerFactory().getLogger(cls)` call sites with `componentLogger(cls)` before their v2 migration builds. Compliance (build 46) has no framework-method shadow to remove: its `adapterLogger()` shadow is in `ComplianceAdapter.java` and is the target of the pending compliance v2 fixup. **(Superseded 2026-08-26: that shadow was removed in build 49, `eba91b2`; `ComplianceAdapter.java` now uses `componentLogger(...)` throughout.)** |
| 2026-06-30 | **`SuiteApiStitchClient` unified transport (Change 3: retire `java.net.http.HttpClient` from Suite API path)**: `openPlatformConnection` is now peer-gated and self-contained: loopback peers get an all-true hostname verifier, non-loopback peers get JDK strict (no override), fail-closed on `getByName` failure. *(Superseded, corrected 2026-10-24 per issue #206: the peer gate was removed when DEF-005 closed; `openPlatformConnection` now sets an all-true `HostnameVerifier` for every peer, loopback or not, mirroring the vendor client. No framework path checked a target certificate's name until the opt-in `getPlatformSslContext(String)` of buildkit 1.0.16.)* ALL Suite API HTTP calls (ambient loopback AND explicit/remote CP) now go through `openPlatformConnection`; `java.net.http.HttpClient` + `insecureSslContext()` are retired from this path. `SuiteApiStitchClient` fields `rawHttpClient` and `isLoopback` removed; `adapter` is now always required. `isLoopbackUrl` is informational-only (builder INFO log). Unit test extended to 18 assertions covering the non-loopback strict-verifier branch. `vcfcf-adapter-base.jar` rebuilt. **Adapter adoption:** rebuild all stitching paks. |
| 2026-06-30 | **`SuiteApiStitchClient` loopback transport fix (prod `certificate_unknown(46)`)**: `java.net.http.HttpClient` performs hostname verification against the cert SAN independently of the trust manager and cannot accept a custom `HostnameVerifier`. On production appliances whose operator-replaced cert has no `localhost` SAN (standard org-PKI practice), the loopback Suite API call fails with `certificate_unknown(46)` — devel's stock VCOps self-signed cert has `localhost` in the SAN and hid this. Fix: added `VcfCfAdapter.openPlatformConnection(String)` (SSL integration section) — an `HttpsURLConnection` wired with `AdapterBase.getSocketFactory()` (the platform `CustomSSLSocketFactory`, which carries the TOFU-survival intercept for unknown certs) and an all-true hostname verifier. Do NOT use `getAdapterTrustManager()` here — it is the strict TOFU `CustomTrustManager` (always throws for unknown certs; vanilla JSSE factory drops the intercept and reproduces a PKIX failure). `SuiteApiStitchClient` now selects the loopback transport (`openPlatformConnection`, `HttpsURLConnection`) when the resolved Suite API host is a loopback address (`InetAddress.isLoopbackAddress()` — not the string `"localhost"`), and keeps the explicit/remote path (`java.net.http.HttpClient`) for non-loopback URLs. Token lifecycle also brought to spec: cached per instance, lazy acquire, single retry on 401, released on `discard()`. `getPlatformSslContext()` javadoc corrected (body uses `getAdapterTrustManager()`, not `getSocketFactory()`). `VcfCfAdapter.insecureSslContext()` remains defined but is no longer the loopback Suite API transport path. Unit test added (`adapter_framework/test/`). `BUILDKIT_VERSION` bumped to `0.2.1`. **Adapter adoption:** rebuild all stitching paks against the updated buildkit. See `knowledge/designs/suite-api-stitcher-tls-auth-cleanup-v1.md` and `specs/20-suiteapi-client-behavioral-contract.md` §5. |
| 2026-06-10 | **`SuiteApiStitchClient` SSL fix — trust-all for localhost Suite API (bug #3)**: `SuiteApiStitchClient.Builder.build()` was calling `adapter.getPlatformSslContext()` which wraps `CustomTrustManager`. `CustomTrustManager.checkServerTrusted()` throws `CustomCertificateException` unconditionally for any unknown cert (including the platform's own self-signed localhost cert), then fires `handleUnknownCertificate` as a side-effect notification. `java.net.http.HttpClient` receives the exception directly — no intercept, no retry — resulting in `SSLHandshakeException`/"PKIX path building failed" every cycle (credentials resolved correctly; SSL was the only failure). Fix: replaced `getPlatformSslContext()` with `VcfCfAdapter.insecureSslContext()` in the stitch client's SSL block. Trust-all is appropriate for the localhost Suite API endpoint (loopback isolation, platform's own self-signed cert). Does not affect `HttpClientBuilder.platformSsl(this)` for target-system connections. **Adapter adoption:** none — rebuild against updated `vcfcf-adapter-base.jar` only. See `knowledge/lessons/suite-api-stitch-ssl-tofu-vs-java-http.md`. |
| 2026-06-10 | **`onDescribe()` controller-side NPE fix (build 44 root cause)**: `VcfCfAdapter.onDescribe()` was calling `getAdapterKind()` which returns null during controller-side bare instantiation (no platform injection). Fix: added `private final String adapterKindKey` field + two keyed constructors (`VcfCfAdapter(String adapterKindKey)` and `VcfCfAdapter(String adapterKindKey, String adapterDir, Integer instanceId)`). `onDescribe()` now resolves kind from `adapterKindKey` first, falls back to `getAdapterKind()`, and throws an actionable message listing both sources if both are null — never reaches `getAdapterDescribeFile(null, …)`. **Adapter adoption required:** subclass constructors must call the keyed super variants (see `knowledge/context/framework_v2_migration.md` §3). `vcfcf-adapter-base.jar` rebuilt (clean, SDK-only). Lesson codified: `knowledge/lessons/controller-describe-bare-instantiation.md`. |
| 2026-06-09 | **Framework default `onDescribe()`**: `VcfCfAdapter.onDescribe()` is now provided by the framework. Loads `describe.xml` via `getAdapterDescribeFile(getAdapterKind(), "describe.xml")`; throws `RuntimeException` with path in message on failure (no silent null). Subclass overrides still win (non-final). Tracked gap in `knowledge/context/framework_v2_migration.md` §3 closed. `vcfcf-adapter-base.jar` rebuilt (clean, SDK-only). Existing adapters (compliance) that hand-roll `onDescribe()` continue to work without change — their override takes precedence. |
| 2026-06-10 | **AmbientCredential path-resolution bug fix**: `CommonConstants.VCOPS` (`"VCF Ops"` — a display name, not a path) removed from path derivation. New resolution order: system property `vcfcf.suiteapi.credential.path` → hard-wired default `/usr/lib/vmware-vcops/user/conf/maintenanceuser.properties`. Failure message now lists all candidates tried. `vcfcf-adapter-base.jar` rebuilt (clean, SDK-only). Compliance needs pak rebuild only — no adapter source change. |
| 2026-06-09 | **Ambient Suite API transport**: `AmbientCredential`, `SuiteApiStitchClient`, `SuiteApiStitcher` added to `com.vcfcf.adapter.stitch`. Adapters opt in via `SuiteApiStitcher.create(this, logger)`. FIPS constraint documented: use SDK `Crypt` only. |
| 2026-06-09 | **v2 rehome**: `VcfCfAdapter` now extends `AdapterBase` directly. `aria-ops-core` (`com.vmware.tvs.*`) eliminated from compile classpath and runtime. New SPI: `VcfCfTester`, `VcfCfDiscoverer`, `VcfCfCollector` (all under `com.vcfcf.adapter.spi`). `RelationshipBuilder` rebuilt on SDK `Relationships` API. `ForeignResourceResolver` decoupled from TVS via `SuiteApiBridge` functional interface. `HttpClientBuilder` default SSL changed to platform trust store. `MetricPusher.property()` bug fixed (was using `isProperty=false`). Build script narrowed to SDK jar only. See `knowledge/context/framework_v2_migration.md` for adapter migration guide. |
| 2026-05-19 | Pak format hard-won lessons documented after 42 install attempts. |
| 2026-05-16 | Pass 23 field evidence added to spec/01. Per-instance single-thread collect confirmed. |

## SDK jar by platform version

### Names, and the jar each line needs (2026-11-11)

The SDK jar differs per platform version. Every appliance keeps the
collector's copy at `/usr/lib/vmware-vcops/common/lib/vrops-adapters-sdk.jar`
(read on all three lab lines 2026-11-11, below); the kit names its copies
`vrops-adapters-sdk-<version>.<build>.jar` for the platform version and
build the bytes come from. A jar's sha256, not its name, decides which
line's leg it covers and what `Adapter-Version-Ref` records. A hand build
compiles against any jar; a release build only against the jars in the
table below (next section).

| Line | Platform | Name in the kit | sha256 | Class files | JDK to read it | Role |
|---|---|---|---|---|---|---|
| 9.0 | VCF Operations 9.0.2.0 build 25137845 | `vrops-adapters-sdk-9.0.2.0.25137845.jar` | `2d53a91fc2b9a99d9b685ed10c1e37a471c2f71f04e7ae0fb2c53fdaa14b4f54` | Java 17 (61) | 17+ | shipped compile target (`--release 11`) and the 9.0 leg (`--release 17`) |
| 9.0 | VCF Operations 9.0.2.0200 build 25431135 | `vrops-adapters-sdk-9.0.2.0200.25431135.jar` | `a8e9ebbdc8c622fb89551d51870220e784f0097ed0800a6f490dfdc74a11119b` | Java 17 (61) | 17+ | recognised as the 9.0 line, like the 9.0.2.0 jar (same 480 classes, Maven metadata differs); not in the runtime repo |
| 8.18.7 | Aria Operations 8.18.7 build 25423534 | `vrops-adapters-sdk-8.18.7.25423534.jar` | `45d54c6403acf535c982a85d658b422f534c36c90ceab78a224dde67b2a640ea` | Java 11 (55) | 11+ | optional compat leg (`--release 11`) |
| 9.1.1.0100 | VCF Operations 9.1.1.0100 build 25795063 | `vrops-adapters-sdk-9.1.1.0100.25795063.jar` | `79f7b12340906359e04f3619dd87c7e67a9493b3fa5d86bdffe9242da67f46f7` | Java 25 (69) | 25+ | optional compat leg (`--release 25`) |

Former names (renamed 2026-11-11, same bytes; the private sdk-runtime repo
has the new names from its PR 10, merge `cff8dbd6eab2621428ad46e25a38dc0e23187b60`).
They still work wherever the kit looks a jar up by name, with one INFO
line. Rows and notes elsewhere in this file dated before 2026-11-11 use
the former names.

| Former name | Name now |
|---|---|
| `vrops-adapters-sdk-2.2.jar` | `vrops-adapters-sdk-9.0.2.0.25137845.jar` |
| `vrops-adapters-sdk-8.18.7.jar` | `vrops-adapters-sdk-8.18.7.25423534.jar` |
| `vrops-adapters-sdk-9.1.1.0100.jar` | `vrops-adapters-sdk-9.1.1.0100.25795063.jar` |

A javac older than the jar's class files cannot read it; build-sdk,
validate-sdk and `build-framework.sh` check the javac major against the
jar's class-file major before compiling and stop with a message naming the
jar, its line, the Java it needs and the Java found. `conf/version.txt`
`Adapter-Version-Ref` is the compile jar's `<version>.<build>` (from its
sha256; an unknown jar: from a `<version>.<build>` file name, else
`unknown`). Appliance side only aria-ops-core's
`UnlicensedAdapter.logAdapterInformation` reads it, as a string in a log
line; `AdapterLoader` reads `Major-Version`, `Minor-Version` and
`Implementation-Version` only (javap, 2026-11-11).

### Known jars only in a release build (issue #343, buildkit 1.0.28)

Owner decision 2026-11-11: "I think we lock it to the known fingerprints
and when we introduce a new base pak or version to target - that's a
release pipeline update", and "if we are handbuilding - we should build
and warn, but CI should hardpin".

| Run | Primary jar (the one that ships) | Each compat jar | On a jar outside the rule |
|---|---|---|---|
| Release: `build-sdk --release` (`VCFCF_RELEASE_BUILD=1`, only the pak repos' tag workflow passes it), or any `build-sdk` / `validate-sdk` with `--require-sdk-compat` (`VCFCF_SDK_COMPAT_REQUIRED=1`) | a known jar of the 9.0 line | a known jar of any line | error, no override: another line's jar is named by line with "pass it with `--sdk-compat-jar`"; an unknown jar by its full sha256 |
| Hand build (neither switch) | same check | same check | one boxed warning (the SKIPPED box's style), then the build goes on; `validate-sdk` warns and exits 0 |

"Known" is a sha256 in `sdk_builder._SDK_COMPAT_LINES`. The check
(`sdk_builder._check_sdk_jars`) runs in build-sdk before the framework
compile, in validate-sdk whenever an SDK jar is present (a refusal is a
validate error), and in the framework pass `build-framework.sh` calls.
`Adapter-Version-Ref` still records what it can for an unknown jar.

The framework jar is part of what ships, so it must be compiled against
the checked primary jar (review W2). `_ensure_framework_jar` reuses an
existing `vcfcf-adapter-base.jar` only when no framework source is newer
than it and its manifest's `X-Vcfcf-Sdk-Sha256` is the sha256 of this
run's primary jar; otherwise it rebuilds, in every mode (`framework:
vcfcf-adapter-base.jar is STALE — it was compiled against sha256 <12 hex>,
and the primary SDK jar <name> is sha256 <12 hex>; rebuilding...`). A jar
built before 1.0.28 carries no such attribute and is rebuilt once. Without
a framework source tree (a runtime-only layout neither the factory nor the
kit has) the jar cannot be rebuilt: a mismatch warns in a hand build and
is an error in a release build. So a hand build with `--sdk-jar <other>`
followed by `build-sdk --release` in the same tree recompiles the framework
against the known jar instead of shipping the one built from the refused
jar.

The shell scripts apply the same rule. Their "release run" is
`VCFCF_SDK_COMPAT_REQUIRED=1` or `VCFCF_RELEASE_BUILD=1` (the switches
`sdk_builder._sdk_jar_release_mode` reads; neither script has a `--release`
flag). Both sides read a switch the same way: leading and trailing
whitespace dropped, then lowercased, then `1`, `true` or `yes` (Python
`.strip().lower()`, shell `switch_value`), so `"1 "` and `" TRUE"` are a
release run in all three places (review W1; before, the shell missed them
and a full `build-framework.sh` compiled against an unknown primary). `build-framework.sh`: a full build checks its primary jar in shell
(it compiles before python runs) against its own `KNOWN_SDK_JARS` copy and
exits 3 on a refusal; the compat jars, and the primary under
`--compat-only`, are checked by `check_framework_sdk_compat` (exit 3).
`run_stitch_tests.sh` ships nothing and runs against any one line's jar,
so its jar plays a compat jar's part: any known jar passes, an unknown one
exits 3 in a release run and warns otherwise. Factory CI's `sdk-compat`
job runs `build-framework.sh --compat-only` with
`VCFCF_SDK_COMPAT_REQUIRED=1` and one of the three runtime-repo jars as
`VCFCF_SDK_COMPAT_JAR`, so every row passes the check (the 9.0 row's 9.0
jar is a valid compat jar).

The test seam for stub jars: in-process tests replace
`_SDK_COMPAT_LINES` with monkeypatch, and shell tests rewrite the table in
a copy of the script. A real build is a separate process started from the
CLI or the workflow and reads the shipped constant; no flag, environment
variable or file reaches it, and tests pin the three tables to each other
and to PROVENANCE.md (`tests/managementpacks/test_sdk_known_jars.py`,
`test_sdk_jar_names.py`).

**SDK classes in a project `lib/` jar (issue #350).** Every
`<project>/lib/*.jar` joins the primary compile classpath, every compat
leg's classpath and the pak, so an SDK jar dropped there (renamed or not)
went around the rule above. `sdk_builder._check_project_lib_jars` reads
each such jar's entries: one carrying a class under
`com/integrien/alive/common/adapter3/` (also under a multi-release
`META-INF/versions/<N>/` directory, which `javac --release N` reads), or one
that cannot be read as a zip, is a problem. It also follows
each jar's manifest `Class-Path`, transitively, resolved against the jar's
directory as javac does, and checks every file it reaches outside `lib/`
the same way (an entry that does not exist is skipped, as javac skips
it). Any problem is refused in a release run (`SdkJarRejected`; a
validate-sdk error) and gets one boxed warning in a hand build, which goes
on. It runs in
build-sdk beside the known-jar check and in validate-sdk whether or not an
SDK jar is present. A vendor jar with no class under that prefix is not
affected. Tests: `tests/managementpacks/test_sdk_lib_sdk_classes.py`.

### Adding an SDK jar (a new platform build or line) is a buildkit release

1. Identify the jar: the platform version and build it comes from (the
   release name from the image or patch, the build from Suite API
   `GET /suite-api/api/versions/current`), its sha256, size, and its
   class-file Java (highest class major minus 44).
2. Add it to `sdk_builder._SDK_COMPAT_LINES` (a `_KnownSdkJar` on its
   line, or a new `_CompatLine` with that line's collector Java), to
   `KNOWN_SDK_JARS` in `adapter_framework/build-framework.sh` and
   `adapter_framework/run_stitch_tests.sh`, and a row to the compile
   targets table of `adapter_runtime/PROVENANCE.md` with its provenance
   section. The tests that tie these tables together fail until all four
   agree.
3. When factory CI or pak CI compiles against it, commit it to the private
   `sentania-labs/vcf-content-factory-sdk-runtime` repo and bump the pinned
   `SDK_RUNTIME_COMMIT` in `.github/workflows/ci.yml` (and the pak repos'
   workflow) and in PROVENANCE.md together; a new line also gets a
   `sdk-compat` matrix row.
4. Add it to the Consumer contract table in
   `.github/release-notes-buildkit.md` and the kit README's "Which jar"
   table (`buildkit.py`), and update the table above.
5. Bump `BUILDKIT_VERSION`, merge, tag `sdk-buildkit-v<version>`; pak repos
   pick it up by bumping their `BUILDKIT_TAG` and checksum file.

### Readings (2026-10-13)

| Source | Jar | sha256 (12) | Notes |
|---|---|---|---|
| devel 9.0.2.0 build 25137845 | `common/lib/vrops-adapters-sdk.jar` and 20+ copies under packs, controller and tomcat | 2d53a91fc2b9 | 1,002,682 bytes; manifest carries no version; Apache Maven 3.3.9, JDK 17.0.16 |
| factory `adapter_runtime/vrops-adapters-sdk-9.0.2.0.25137845.jar` (then named `-2.2.jar`) | the buildkit's compile target | 2d53a91fc2b9 | byte-identical to devel's |
| prod 9.1.1 (both nodes) | `common/lib/vrops-adapters-sdk.jar` and 31 copies, one named `vrops-adapters-sdk-9.1.1.0.jar` | 9e905f1a5164 | 1,001,089 bytes; Maven JAR Plugin 3.5.0, Java-Version 25; 512 entries vs 518 |
| Aria Operations 8.18.7 build 25423534 (devel_8_18 node, same bytes on its Cloud Proxy), read 2026-10-24 | `/usr/lib/vmware-vcops/common/lib/vrops-adapters-sdk.jar` (and the identical `-1.0.jar`); factory name `vrops-adapters-sdk-8.18.7.25423534.jar` (then `-8.18.7.jar`), the 8.18 compat leg at `--release 11` (issue #252); binary not committed (never commit it to this public repo); in the private `vcf-content-factory-sdk-runtime` repo (its PRs 7 and 8, merged 2026-10-24), where factory CI's `sdk-compat (8.18.7)` row fetches it; lab copy on the holding share at `/mnt/holding/vendor/vcf-ops-8.18.7/extracted-jars/` (local-only); provenance in `src/vcfcf_managementpacks/adapter_runtime/PROVENANCE.md` | 45d54c6403ac | 965,383 bytes; 471 classes, class major 55 (Java 11), any JDK 11+ reads it; the collector and Cloud Proxy run OpenJDK 11.0.30; lacks 11 members 2.2 has (AdapterBase 2, CustomTrustManager 7, AdapterDescribe 2), adds none |
| 9.1.1.0100 build 25795063 (devel_9_1's build), from the appliance OVA, read 2026-10-23 | `common/lib/vrops-adapters-sdk.jar` (and the identical `-1.0.jar`) in `vmware-vcops-9.0.0.0-25794169` RPM; extraction chain in `src/vcfcf_managementpacks/adapter_runtime/PROVENANCE.md`; binary not committed (the public repo keeps Broadcom jars out); in the private `vcf-content-factory-sdk-runtime` repo (its PR 7, merged 2026-10-24; issue #250 closed), where factory CI's `sdk-compat (9.1.1.0100)` row fetches it with the `SDK_RUNTIME_SSH_KEY` deploy key; lab copy on the holding share at `/mnt/holding/vendor/vcf-ops-9.1.1.0100/extracted-jars/` (local-only); the 9.1 compat leg at `--release 25` | 79f7b1234090 | 1,001,091 bytes; not the prod 9.1.1.0 bytes (the 0100 patch rebuilt it); Maven JAR Plugin 3.5.0, Java-Version 25, class major 69; 512 entries, same 6 added / 12 removed vs 2.2 as prod |
| all three | `aria-ops-core-8.0.0.jar` | 8743cc28a010 | only inside the Synology MPB adapter's own lib; absent from `common/lib` |

Class delta between the two SDK jars: only in 9.1.1, `LIExtractedFieldDescribe`,
`vcd/CalculationModelDescribe`, `vcd/RecurringChargesDescribe`,
`Legacy{INI,Properties,XML}Configuration`; only in 9.0.2 and ours,
`adapter3/RollUpType`, `Logger$1`, `VcopsLicenseEdition$1`, `CPURateDescribe$1`
and a few `describe/policy/vcd/*Describe` classes. No framework or adapter
source references a class that 9.1.1 dropped. Since buildkit 1.0.15 (issue
#211) that is checked, not assumed: everything that ships is still compiled
against the 9.0.2 jar, and build-sdk, validate-sdk and `build-framework.sh`
compile the same source a second time against the 9.1.1.0100 jar
(`adapter_runtime/vrops-adapters-sdk-9.1.1.0100.25795063.jar` or
`VCFCF_SDK_COMPAT_JAR`), keep nothing, and fail on anything unresolved.
Scope: only the SDK jar is swapped. The compat classpath keeps the
9.0.2-era `alive_common.jar` and `alive_platform.jar` (and the pak's own
`lib/`), so their own 9.1.1 drift is not checked; checked 2026-10-23, they
share 0 classes with either SDK jar and provide none of the 12 classes
9.1.1 dropped, so they mask nothing today.
Measured 2026-10-23: JDK 17 javac cannot read the 9.1.1 jar on a classpath
(`class file has wrong version 69.0, should be 61.0`, even with
`-source 11 -target 11`), so the pass needs JDK 25; Temurin 25.0.5 with
`-source 11 -target 11` reads it and reports a reference to the dropped
`adapter3.RollUpType` as `cannot find symbol`. Without the jar or JDK 25 the
pass is skipped with a warning (`VCFCF_SDK_COMPAT_REQUIRED=1` makes that a
failure). The framework and all seven Java paks (compliance, unifi,
synology, vcommunity, vcommunity-os, vcommunity-vsphere, template) pass it
(2026-10-23). JDK 25 also
flags `ThreadDeath` (used in `VcfCfAdapter`'s catch of fatal errors) as
deprecated for removal; it still exists in Java 25, the 9.1.1 collector's
runtime. Jar provenance: `src/vcfcf_managementpacks/adapter_runtime/PROVENANCE.md`.
Since issue #252 the 9.1.1.0100 jar is one of three per-line legs: 8.18.7
(`--release 11`), 9.0 (the 9.0.2 jar again, `--release 17`) and 9.1.1.0100
(`--release 25`), each at its line's collector Java so each line's own
class library is checked, each on its own JDK. The shipped compile uses
`javac --release 11` rather than `-source 11 -target 11`, so the Java 11
library API is enforced for what ships (the 8.18 collector runs Java 11).
`--release` does not change which class-file versions javac reads on the
classpath, measured 2026-10-24: JDK 17 with `--release 11` reads the 9.0.2
jar (Java 17), and Temurin 25.0.5 reads the 9.1.1.0100 jar (Java 25) at
both `--release 11` and `--release 25`. With `-source 11 -target 11` the
old 9.1.1 pass checked Java 25's library; `--release 11` on every leg would
have checked only Java 11's, which is why the legs use their own release.
Devel's one outlier is the `VrAdapter` pack's bundled copy (0f2f3a8c5722, a
smaller build). The `2.2` and `1.0` in appliance file names are names, not
versions; the kit's own names carry the version and build (2026-11-11).

### Re-read over SSH, all three devel appliances (2026-11-11)

Read-only (find, sha256sum, python zipfile in place, `sftp ls`); no jar
left a box. Corrects the devel row above: devel is no longer 9.0.2.0
build 25137845. It was patched 2026-10-14 to 9.0.2.0200 (pak
`vRealizeOperationsManagerEnterprise-902020025431133`; Suite API
`versions/current`: "VCF Operations 9.0.2.0" build 25431135; RPM
`vmware-vcops-9.0.2.0-25429562`), and its jar is new bytes.

| Appliance | Suite API version, build | `common/lib/vrops-adapters-sdk.jar` sha256 (12), size | Class major | Collector Java | Matches recorded |
|---|---|---|---|---|---|
| devel | VCF Operations 9.0.2.0, 25431135 (9.0.2.0200) | a8e9ebbdc8c6, 1,002,682 | 61 (Java 17), 480 classes | OpenJDK 17.0.16 | no (2d53a91fc2b9 is 9.0.2.0 GA; not on the box any more) |
| devel_8_18 | VMware Aria Operations 8.18.7, 25423534 | 45d54c6403ac, 965,383 | 55 (Java 11), 471 | OpenJDK 11.0.30 | yes |
| devel_9_1 | VCF Operations 9.1.1.0, 25795063 (9.1.1.0100) | 79f7b1234090, 1,001,091 | 69 (Java 25), 474 | OpenJDK 25.0.3 | yes |

- The 9.0.2.0200 jar is a rebuild, not an API change: per-entry CRC32 and
  size are identical to the 2.2 jar for all 480 classes; only
  `META-INF/maven/.../pom.properties` (build timestamp) and `pom.xml`
  (`bora-25137845` vs `bora-25429562` build paths) differ. It compiles the
  same, but its sha256 matches no line in `_SDK_COMPAT_LINES`.
- Version strings disagree on every box: `lastbuildversion.txt` and the RPM
  say 9.0.2.0 / 8.18.6 build 25423535 / 9.0.0.0 build 25794169; trust the
  Suite API and the `vrops-init` RPM (9.0.2.0200, 8.18.7.0, 9.1.1.0100).
- Collector classpath on all three: `user/conf/collector/wrapper-classpath.conf`,
  `wrapper.java.classpath.60=%ALIVE_BASE%/common/lib/vrops-adapters-sdk.jar`
  (`.61=` on 9.1). That is the canonical copy; `common/lib/vrops-adapters-sdk-1.0.jar`
  beside it is the same bytes.
- Every other `vrops-adapters-sdk*.jar` (`find / -xdev`: 26 on devel, 19 on
  8.18, 33 on 9.1) is a copy inside a webapp (`tomcat-enterprise`,
  `tomcat-web-app`, `vmware-casa`), a controller plugin, or a pack's own
  `user/plugins/inbound/<pack>/lib/`. All are the canonical bytes except
  devel's `VrAdapter` copy (0f2f3a8c5722, 847,726 bytes, Java 8 major 52).
  Versioned names: only `-1.0` everywhere, plus
  `LogAssistAdapter/lib/vrops-adapters-sdk-2.2.jar` on devel and
  `LogAssistAdapter/lib/vrops-adapters-sdk-9.1.1.0.jar` on 9.1 (both
  canonical bytes). No `-2.2` file on 8.18.
- Absent on all three: `/usr/lib/vmware-vcops/common-lib/` (the directory),
  `common-lib/vrops-adapters-sdk-2.2.jar`, and
  `/usr/lib/vmware-vcops/suite-api/` (the directory). The Suite API's copy is
  `tomcat-enterprise/webapps/suite-api/WEB-INF/lib/vrops-adapters-sdk-1.0.jar`
  (canonical bytes, mode 640 admin:admin).
- Fetching: the canonical jar is 644 admin:admin in a 755 dir, so any SSH
  user can read it; root SSH was on (`PermitRootLogin yes`, sshd enabled) and
  `sftp ls` of the path works on all three, so `scp` (SFTP mode) of
  `common/lib/vrops-adapters-sdk.jar` is realistic where SSH is enabled.
  Root's password expires on 8.18 and 9.1 (90 days) and an expired one
  blocks scp. 9.1 has no `unzip`, none has `xxd`.

### API delta for the classes we use (read 2026-10-13)

Class files: every class in the 9.0.2 jar is major version 61 (Java 17);
every class in the 9.1.1 jar is major 69 (Java 25), so the 9.1.1 collector
runs Java 25 and compiling against the 9.1.1 jar needs JDK 25. Our adapters
target Java 11 bytecode and run on both.

Public API (`javap -public`, JDK 25) of the 22 SDK classes our framework and
the compliance, unifi, synology and vcommunity adapters import: 21 identical.
The one difference is additive: `adapter3.describe.AdapterDescribe` gains
`getDictionaryDir()`, `getLiExtractedFields()` and `setLiExtractedFields(...)`
in 9.1.1. Nothing we call was removed or changed signature.
