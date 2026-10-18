# Fusion's Tool Library web app - what it is, how it works, what an add-in can reuse

Read-only investigation of the Fusion install (2026-10-18, Fusion Insider build
`webdeploy/pre-production/5503b0b9676439c522153cb8fa3fc340b9bdc9b1`), done with grep / strings /
python only. No Autodesk code is reproduced here; only paths, names, formats and behaviour, which
are interoperability facts.

Notation: `ROOT` = `<Autodesk Fusion.app>/Contents/Libraries/Applications/CAM360/`,
`TL` = `ROOT/tool-library/`, `IDX` = `TL/static/js/index-<hash>.js` (~18 MB React bundle; offsets
below are character offsets into the build named `index-Dt90HiXt.js`).

## Headline: the page does not build tool meshes - Fusion's C++ does

- The names `MillingToolGeometry`, `HolderGeometry`, `ProbeToolGeometry`, `*TurningToolGeometry`,
  `CircleSegment*Geometry` in the bundle are JSON-Schema titles / `$id`s describing the tool JSON
  (e.g. `https://cam.autodesk.com/tool-data/spinning/milling/CircleSegmentMillingToolGeometry.schema.json`),
  not mesh builders. `LatheGeometry` / `CylinderGeometry` / `ExtrudeGeometry` hits are inside the
  bundled Autodesk LMV viewer (library code).
- Tool geometry arrives from Fusion as Wavefront OBJ text, one OBJ per component, produced by
  `ROOT/libIronToolLibrary10.dylib` (`Iron::ToolLibraries::WavefrontJsonToolRender`,
  `Iron::Tools::ToolRenderer`, `Iron::ToolSegmentStream`). Component names in that dylib:
  `insert, toolBlock, cs_x, cs_y, cs_z, probe_tip, flute, shoulder, shaft` (+ `holder`).
- Therefore the mesh rules (how segments stack, how LB places the tool, insert/holder/block
  composition, probes) exist only as compiled C++. They have to be re-implemented from the JSON
  contract and compared against screenshots of the real dialog.

## 1. Entry point and loading

- The only web app under `Contents/Libraries/Applications/*/` is `TL/index.html` (Vite build; module
  script `static/js/index-<hash>.js`, stylesheet `static/css/index-<hash>.css`). No machine-library,
  post-library or setup-sheet web app exists in this build.
- `index.html` reads `?theme=` (`Light Gray` default; `Dark Blue`, `Dark Gray`; surface colours
  `#ffffff`, `#454f61`, `#535353`).
- The app parses `window.location.search` for `language`, `loadFromCheckpoint`,
  `serverType` (`NONE` | `DUMMY` | `FUSION_DESKTOP` - Fusion passes `FUSION_DESKTOP`; `DUMMY` runs
  against an in-memory sample database), `errorReportingMode` (`AUTOSEND` | `USER_CONFIRM`),
  `libraryMode` (`MANAGE` default | `SELECT` | `EDIT_TOOL_PAGE_ONLY` | `EDIT_TOOL_IN_MANAGE`).
- Host side: `ROOT/NaNeuCAMUI10.dylib` (`IronUI::ToolLibraryWebDialog`, `ToolLibraryPlatformDialog`
  with `forwardToBrowser` / `navigateToToolLibrary`, `ToolLibraryJavaScriptHandler`,
  `addCustomJavascriptCommands`). The URL is assembled at run time:
  `file://.../tool-library/index.html?serverType=FUSION_DESKTOP&language=..&theme=..&libraryMode=..`.
- Feature flags (in `libIronCore10.dylib` and the featureflags XMLs): `tool-library-v4-geometry-refactoring`,
  `-tool-orientation`, `-shoulder-diameter`, `-corner-chamfer-end-mills`, `-face-mill-improvements`,
  `-dynamic-tool-preview-release`, `tool-library-tool-block`, `tool-library-platform-hub-tool-libraries`,
  `tool-library-platform-ui`, `tool-library-associativeTools`.

## 2. Host <-> page bridge (private; NOT the add-in palette API)

- Page -> host: `window.neutronJavaScriptObject.executeQuery(commandName, jsonString)`
  (`IDX@12653737`), payload `JSON.stringify({id, ...args})`; the page polls for the object (1000 x
  500 ms; error "Couldn't connect to Fusion").
- Host -> page: `window.neutronJavaScriptHandler.handle(commandName, jsonString)` carrying the same
  `id`; a request-id -> promise map resolves it. `AutomationAction` is pushed by the host.
- No `adsk.fusionSendData` / `fusionJavaScriptHandler` anywhere: an add-in palette cannot obtain
  these objects, so the page cannot be hosted or driven by an add-in.
- Command enum (`IDX@1914037`): libraries `CreateLibraries, EditLibraries, DeleteLibraries,
  DuplicateLibraries, ExportLibraries, ImportLibraries, ImportConfirmedLibraries, CreateHubLibrary,
  RefreshHubLibraries, VendorToolLibraries, ToolLibrary, ToolLibraryNodes, CreateFolders,
  EditFolders, DeleteFolders`; tools `CreateTools, EditTools, DeleteTools, FetchTools,
  GetLatestTools, PullHubTools, ImportTools, ImportConfirmedTools, PasteNodes, PasteTools,
  BreakToolAssociations, NextAvailableToolNumber, FetchUnusedDocumentToolIds`; CSV
  `ConvertCsvToTools, ConvertToolsToCSV`; definitions `ParameterDefinitions, StrategyDefinitions,
  StockMaterialDefinitions`; 3D `ToolRender, Import3DTool, StartEdit3DToolGeometry`; lifecycle
  `WakeWhenReady, LoadingCompleted, Close, OnlineStatusChange, OpenExternalLink, ToolTip,
  SetUserPreferences, ReportError, AnalyticsEvent, SelectToolForOperation, AutomationAction`.
- 221 JSON Schemas under `https://cam.autodesk.com/...` (`tool-data/*`, `tool-library-data/*`,
  `command/*`, `parameter/*`, `import/*`, `tool-render/ToolRender`) document the tool and node JSON
  exactly: `grep -o 'cam.autodesk.com/[a-zA-Z/-]*\.schema\.json' IDX | sort -u`.
- `ToolRender` request (`IDX@15410100`): `{presetID?, tool:{gaugeLength, geometry, holder, segments,
  shaft, "tapered-type", "tool-block", turningSetup, type, unit}}`. Response (`IDX@617921`):
  `{error?, obj:{<component>: string[] /* OBJ lines, no line endings */}}`. Errors seen: "Failed to
  restore 3D tool block geometry.", "Failed to restore 3D holder geometry.".

## 3. The tool JSON contract (from the bundled schemas)

- `CommonSpinningToolGeometry` (`IDX@539533`): `DC` cutting diameter, `DCX` max cutting diameter,
  `LB` length below holder ("distance that the tool tip extends from the end of the holder"), `LCF`
  flute length, `NOF` flutes, `OAL` overall length, `SFDM` shaft diameter, `TA` taper angle
  (included), `RE` corner radius, `SIG` point angle, `TP` thread pitch, `thread-profile-angle`,
  `tip-diameter`, `tip-length` (center drill), `tip-offset` (form mill compensation point),
  `shoulder-diameter`, `shoulder-length` ("Length Below Shank"), `assemblyGaugeLength` ("Assembly
  height below gauge line"), `CSP`, `HAND`. Circle-segment tools add `axial-distance,
  lower-radius, profile-radius, upper-radius` (`IDX@553852`).
- `holder` = `{type:"holder", gaugeLength, segments:[{height, lower-diameter, upper-diameter}]}`
  (`IDX@524996`, `ShaftSegment` `IDX@538551`); `shaft.segments` uses the same segment type.
- Tool block = `{type:"tool block", geometry:{3DGeometry{id...}, orientationType:"axial"|"radial",
  numberOfTools, numberOfAttachmentPoints, machineSideConnectionType, adaptiveItemSize}, post-process}`;
  its mesh is imported STEP delivered as the OBJ `toolBlock`.
- Turning inserts / holders are parameter schemas only (`EditInsert*`, `EditHolderTurningGeneral*`
  chunks; insert letters A B C D E K M R S T V W); outlines and orientation come from the host.
  `stickout` of a turning tool block is applied as an X offset.
- Reasonable inferences (verify against the real dialog): holder = `segments` revolved about the
  tool axis; LB = tip length below the holder end; gauge line at `assemblyGaugeLength` (holder
  present) or `gaugeLength` (no holder) above the tip (`IDX@15410100`).

## 4. Output conventions the preview relies on (ToolPreviewRenderContainer / ToolPreviewRender)

- OBJ parsed by three's OBJLoader; one child mesh expected; material replaced by
  `MeshLambertMaterial({color, reflectivity:.8, side:FrontSide})`.
- Tool axis is OBJ +Z with the tip at the origin, shank/holder toward +Z (the non-LMV path does
  `rotateX(-pi/2)` for a Y-up view; the gauge plane is drawn at `y = gaugeLineHeight`).
- Vertices are in the tool's own unit; the page only rescales in DUMMY mode (x 25.4 or /25.4).
- Component colours: `flute` and `insert` `#faa21b`, `holder` `#6bc1e8`, `shaft` `#979797`,
  `toolBlock` `#eeeeee`, `probe_tip` `#942138`, `cs_x` `#de2121`, `cs_y` `#6b9629`, `cs_z` `#1758a8`,
  anything else gray. LMV mode dims other components to opacity 0.3 when one is focused; `insert`
  gets polygonOffset (-0.1, -1) to avoid z-fighting with the holder.

## 5. The two renderers and their look

- `updateLMVDisplay` (default true) selects the Autodesk Viewer (LMV) mode; the pure-three
  ToolPreviewRender is the fallback orthographic view.
- ToolPreviewRender: WebGL renderer (software fallback), white clear colour, canvas fills
  `#container` (ResizeObserver); `OrthographicCamera(0,0,0,0,-1000,1000)` with l/r/b/t = +-w/2, +-h/2,
  positioned at the bounding-box centre, z = centre.z + size.z/2 + 500, zoom =
  `min(w/size.x, h/size.y) * 0.7` (30 % margin). Lights: key white SpotLight 0.75 at
  `(cx - tan(0.611)L, cy + tan(0.611)L, L)`, fill white SpotLight 0.25 at `(cx + tan(0.463)L, cy, L)`
  (L = bounding-box diagonal), ambient white 0.5. Overlays: gauge line black width 5 at
  y = gaugeLineHeight with a `#d9d9d9` @0.5 plane above it; focused segment highlight `#fbb549`
  @0.5 spanning the segment's Y range; a scale grid with unit steps (inches
  `[1/64,1/32,1/16,1/8,1/4,1,4,12,36,360]`, mm `[.1,1,5,10,20,50,100,1000]`; minor = step x10 mm /
  x8 in, kept >= ~15 px apart). `#overlay` (bottom 3 %, left 3 %, width 94 %) holds the legend.
- LMV mode: `Autodesk.Viewing.GuiViewer3D`, bimwalk/section/layerManager/boxSelection/measure
  disabled, `document:"./svf/dummy.svf"`, `env:"Local"`, WebGL1, antialias, `fusionOrbit`,
  extensions `FusionOrbit` + `ViewCubeUi` (120x120), toolbar/panels hidden; the tool is an overlay
  scene `my_scene`. Background `#ffffff` (surface level100 of the light table; CSS `#viewer`
  follows the theme). Orthographic camera fov 45 at `(cx, (cy - A) i, cz)`, A = `max(size.x,
  size.z) * 2` (x4 when a segment is focused), up (0,0,1) = Front view; turning tools with the
  orientation flag use up (1,0,0), i = -1. Overlay unit `distance/225` per px; gauge plane
  `#d9d9d9` @0.5 depthWrite off + black 2 px marker; grid major black 2, minor `#007fc6` 1.5,
  subdivision `#074b78` 1; origin black circle r = 1.5 zoom; compensation point red cross (form
  mills, Front/Back only); axis labels +X/-X red, +Y/-Y lime, +Z/-Z blue (64 px ArtifaktElement).

## 6. Library browser UI worth mirroring

- Tree roots (dev sample `IDX@8534549`): `all://` "User Libraries" ( `document://` "Documents" with
  "Active Document" and "Associated Tools"; `hub://` "Hub Libraries" > "Tool Library" > libraries and
  folders; `cloud://`; `toollibraryroot://Local`), `systemlibraryroot://Samples` "Fusion Library"
  (read-only), `vendor://<Vendor>/<Library>` (Haas, Renishaw, Tormach, ...).
- Node types: folder `{type:"folder", name, url, parent, readonly}`, library `{type:"library"}`,
  document `{type:"document", activeDocument, setups:[{name, operations:[{name, strategyID,
  toolID}]}]}` (this is how "tools used in this document" and per-setup lists are shown), setup nodes.
  Tooltips like "Contains tools stored on your device." (`IDX@459144`).
- Right panel tabs `Filters` / `Info`; parameter filters (Enum, Number =, >, range, ToolType,
  Inactive; schemas `command/preferences/filters/*`); sorting; per-node enable/disable; hub sync
  state per tool (`UP_TO_DATE`, ...); document associations; CSV import/export; library import/export;
  paste/duplicate; modes Manage / Select / Edit-tool; edit page = tabs per tool type (Cutter,
  Holder, Shaft, Setup, Insert, Cutting Data, General, Post Processor, Issues), one lazy chunk each.
- Assets: `res/ui` holds only `forge-logo.png`; tree/tool-type icons are inline data URIs in the
  JS; `res/locales` has 22 locales; `static/js/<locale>-*.js` are string tables.

## 7. Licensing / reuse

- `static/js/three.module-<hash>.js` is minified three.js **r127** (MIT; header stripped). Vendor an
  official `three@0.127.0` build (or newer; `*BufferGeometry` names were renamed from r144), never
  Autodesk's minified copy.
- Everything else (`index-*.js`, `ToolPreviewRender*.js`, `Scale-*.js`, `renderer-*.js`,
  `Edit*.js`, `extensions/*` LMV, the CSS, the schemas, the bundled Autodesk Viewer) is proprietary:
  re-implement from behaviour, do not copy.
- Colour constants, file formats and JSON key names are interoperability data, usable as spec.

## Summary

- **Borrow:** three.js (official build); the JSON contract (schemas as documentation); the look
  (colours, camera, lights, gauge plane, grid steps, 0.7 margin); OBJ conventions (axis +Z, tip at
  origin, component names); the tree model / URL scheme ideas.
- **Re-implement:** all mesh generation (flutes: cylinder, taper, ball, bull, drill point, chamfer,
  thread, form, dovetail, barrel, lens, oval; holder and shaft revolve from segments; LB positioning;
  shoulders; probes; turning inserts, holders, blocks), every line of page code, and hub/local/cloud
  browsing via the Fusion API (`CAMManager.libraryManager.toolLibraries`).
- **Impossible from an add-in:** hosting or driving Autodesk's page (needs the private neutron
  bridge); obtaining Fusion's real OBJ tool meshes (no API). Running `index.html` with
  `serverType=DUMMY` would work technically but means redistributing the proprietary bundle.

Files for re-checking: `TL/index.html`; `TL/static/js/index-<hash>.js` (bridge @12653737, command
enum @1914037, ToolRender schema @617921, geometry schemas @524996-@556090, node tree @8534549,
request builder @15410100); `ToolPreviewRender-*.js`, `ToolPreviewRenderContainer-*.js`,
`ToolPreviewRenderLMV-*.js`, `Scale-*.js`, `renderer-*.js`, `three.module-*.js`; `TL/static/css/*`;
host side `ROOT/NaNeuCAMUI10.dylib`, `ROOT/libIronToolLibrary10.dylib`, `ROOT/libIronCore10.dylib`
(`strings -a`).
