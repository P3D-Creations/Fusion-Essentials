# Fusion CAM operation dialog: where the Sandvik/CoroPlus button text comes from, and what can change it

Static analysis only (strings, nm, otool, codesign -d). Nothing run, nothing modified. Install root `$F` =
`~/Library/Application Support/Autodesk/webdeploy/pre-production/5503b0b9.../Autodesk Fusion.app/Contents`
(`$C` = `$F/Libraries/Applications/CAM360`). The production build has the same strings (spot-checked
`libIronCore10.dylib`, `NaNeuCAMUI10.dylib`). Items marked INFERRED come from symbol names/disassembly, not a live run.

## Short answer

- The visible text is NOT in any editable resource for English. "Select Assembly...", "Edit Assembly...", "Get Tool
  Recommendation", "Get Cutting Data", "Select workpiece material..." and the "Opens the Sandvik dialog for ..."
  tooltips are English literals compiled into `libIronCore10.dylib` (and "Get Cutting Data" also in `NaNeuCAM10.dylib`).
  "Powered by CoroPlus" is compiled into `NaNeuCAMUI10.dylib` (and `NaNeuCAM10.dylib`).
- The widget tree is a Qt uic form compiled into `NaNeuCAMUI10.dylib`. There is no .ui/.qss/.qm/QML/JSON dialog file.
- The text goes through Fusion's own `Iron::LocaleRegistry`, which is looked up lazily at display time by a 4-byte
  message id, keyed by the English string itself. That registry has exported C++ entry points, so a runtime override
  from an add-in (Python ctypes) is plausible with no file patching. Not tested; needs a 10-minute live check.
- No supported API changes the text. The pre-event args have only `contextObject` + five booleans.

## 1. Where the strings live

Localisation mechanism: hsmworks-style XML locale files, `$C/Data/Translations/<language>_<cc>.xml`
(`german_de.xml`, `french_fr.xml`, `spanish_es.xml`, `italian_it.xml`, `japanese_jp.xml`, `korean_kr.xml`,
`polish_pl.xml`, `portuguese_pt.xml`, `turkish_tr.xml`, `chinese_cn.xml`; plus `featureflags.*.xml`). Format:
`<message name="ENGLISH TEXT">translation</message>`. The key IS the English source string; there are no resource ids.
There is NO English file (no `english*.xml`; `find -iname "*english*"` finds only unrelated files). English text is
the key registered from code. Evidence the baseline is code: libIronUtils10 message "Failed to load English baseline
'%1'." and `LocaleRegistry::registerBaselineFromXml`; the translations folder is fixed as
`<installData>/Translations` (`Iron::IronApplication::getTranslationsFolder`, libIronCore10).

What the XMLs contain (german_de.xml, same keys in the other nine):
- line 4892 `<message name="Get Cutting Data">Schnittdaten abrufen</message>`
- line 8746 `<message name="Powered by CoroPlus%1">Unterstuetzt von CoroPlus%1</message>` (%1 = the registered mark)
- line 8130/8131 tooltips "Opens the Sandvik dialog for retrieving cutting data." / "...selecting workpiece material."
- NOT present in any XML: "Select Assembly...", "Edit Assembly...", "Get Tool Recommendation", "Select workpiece
  material..." (so they are never translated; appear English in every language).
- Supported language codes in libIronUtils10 (wide strings, 0xfd600-0xfd7fc): chs, cht, cn, tw, pt, cz, fr, de, it,
  jp, kr, pl, ru, es, hu, tr (+ English baseline).

Compiled-in literals (Mach-O universal; file offsets are into the fat file, x86_64 / arm64):

| String | File | x86_64 | arm64 |
|---|---|---|---|
| `Select Assembly...` | libIronCore10.dylib | 0x329bd0c | 0x76842e5 |
| `Edit Assembly...` | libIronCore10.dylib | 0x329bcd2 | 0x76842ab |
| `Get Tool Recommendation` | libIronCore10.dylib | 0x329bcf4 | 0x76842cd |
| `Get Cutting Data` | libIronCore10.dylib | 0x329bce3 | 0x76842bc |
| `Opens the Sandvik dialog for selecting assembly.` (tooltip) | libIronCore10.dylib | 0x32b2bf1 | 0x769b1ca |
| `Powered by CoroPlus%1` (message key) | NaNeuCAMUI10.dylib | 0xc00d71 | 0x2eed38f |
| `Powered by CoroPlus` + U+00AE (uic default) | NaNeuCAMUI10.dylib | 0xc00e19 | 0x2eed437 |
| `Powered by CoroPlus%1`, `Get Cutting Data` | NaNeuCAM10.dylib | 0x364fe1 / 0x346534 | 0xcb3bc3 / 0xc95106 |

These are in one big message-registration function in libIronCore10 (arm64 0xea36d8 "Edit Assembly...", 0xea52c4
"Select Assembly...", each preceded by `bl LocaleRegistry::get()` then `registerMessage`). The literals sit in a pooled
cstring table next to "Safe Z Offset", "Tool Params", "Shallow Cut Direction".

Param ids (UTF-32 wide strings, libIronCore10 0x30a8718..0x30a8908 and NaNeuCAMUI10 0xa43b1c..): `sandvik_tool_params`,
`sandvik_select_assembly`, `sandvik_get_tool_recommendation`, `sandvik_get_cutting_data`, `sandvik_set_material`,
`sandvik_edit_assembly`, `sandvik_material_text_proxy`; plus `sandvikMaterialId`, `sandvikMaterialDisplayText`
(libIronCore10 0x2e820fc/0x2e82144) as stored IronObject properties.

If someone patches files: a Fusion update replaces the whole webdeploy folder (new hash directory), discarding any edit.
Editing a `<lang>.xml` only helps users whose Fusion language is that language, and only for the keys that exist
(Get Cutting Data, Powered by CoroPlus%1, the two tooltips).

## 2. How the dialog builds the elements (symbols, INFERRED call chain)

NaNeuCAM10.dylib (server side, event plumbing):
`IronServer::SandvikIntegrationEventSource` (singleton `get()`, `subscribe`, `fireIntegrationInit`,
`fireIntegrationAction`), `SandvikIntegrationInitEvent(IronObjectInfo*)`,
`SandvikIntegrationActionEvent(IronObjectInfo*, std::string action)`.
CAMXLayer10.dylib (API layer): `Xl::CAM::SandvikIntegration::onIntegrationInit` -> fires `SandvikPreIntegrationEvent`
to the add-in, copies the five show flags into parameter visibility; `onIntegrationAction` -> fires
`SandvikIntegrationEvent` with the action string. Source files named in strings:
`.../CAMXLayer/Classes/CAM/SandvikIntegration/XLayerSandvikIntegration.cpp` and `...Events.cpp`.
Also `Iron::Analytics::HSM::SANDVIK_INTEGRATION_ACTION(string)` telemetry on each click.

NaNeuCAMUI10.dylib (UI):
1. `IronUI::ParamUI::initSandvikIntegration()` (arm64 0x1f2ef0) subscribes to an IronObjectChanged callback and fires the init event.
2. `IronUI::ParamUI::createSandvikIntegrationActionButtons(CommandInputSet*, shared_ptr<Parameter>, vector<pair<shared_ptr<Parameter>, std::string>>)`
   (0x1fbdcc) builds the input. The vector pairs each Iron parameter with an action string; the four literals
   `selectAssembly`, `getToolRecommendation`, `getCuttingData`, `setMaterial` are loaded at 0x1f555c..0x1f570c, `editAssembly` separately.
3. `IronUI::SandvikIntegrationActionCommandInput::make/ctor/buildWidget` (0x68e5d0 / 0x68e71c) wraps
   `IronUI::SandvikIntegrationActionCommandInputWidget` (a QFrame subclass with a `QtFlowLayout`).
4. The look is `Ui_SandvikIntegrationCommandInput::setupUi(QFrame*)` (0x68d98c), a uic-generated form with object names:
   `brandingLabel` (QLabel), `frame`, `verticalLayout_2`, `horizontalLayout`, `m_placeholderButton1..3` (QPushButton,
   text "placeholder"), `m_materialDisplayInfoLabel` ("TextLabel"), `m_selectedAssemblyDisplayInfoLabel` ("TextLabel2").
5. `buildWidget` first calls `hidePlaceholderButtons()`, then for each (parameter, action) pair calls
   `QString::fromUcs4(<parameter title, localised>)` + `QAbstractButton::setText` on the next placeholder, `show()`, and
   `QObject::connect` to a lambda that builds `SandvikIntegrationActionEvent(ironObject, action)` and calls
   `SandvikIntegrationEventSource::fireIntegrationAction`. So button text = the Iron parameter's title; the click is
   routed by the action string, not by the text (changing the text does not change what a click does).
6. The caption: the widget ctor (0x68d5b8..0x68d7c4) does `LocaleRegistry::get()->registerMessage("Powered by CoroPlus%1")`,
   `LocalizedMessage::c_str()`, `QString::fromUcs4`, `QString::arg(QChar U+00AE)`, `QLabel::setText` on brandingLabel
   (the plain "Powered by CoroPlus(R)" in setupUi is overwritten by this). Also a `setStyleSheet` on the frame.
7. Selected-assembly row: `updateAssemblyDisplayText()` reads `IronObject::getSandvikSelectedAssemblyText()`, appends
   the literal ` <a href="#">` ... `</a>` and the "Edit Assembly..." title, shows it; link activation fires `editAssembly`.
   Material row: `updateMaterialDisplayText()` reads `getSandvikMaterialId()` / `getSandvikMaterialDisplayText()`.

Does `SandvikIntegration.settings` feed the UI? No evidence. It is an `Ns::Option<std::wstring>` named `UserSettings` inside
option group `SandvikIntegration` (CAMXLayer `SandvikIntegrationOptionGroup`, arm64 0x22fb98/0x22fc00); the string
"UserSettings" does not occur in NaNeuCAMUI10. Storage only.

Other API members (cam.py stub / SandvikIntegration.h) beyond what we knew: `getStockMaterialId/Text(Setup)` and
`setStockMaterialId/Text(Setup, str)` ("text will be displayed in the user interface" - this is the material row text
above). `SandvikPreIntegrationEventArgs` has exactly: `contextObject`, `showSetMaterial`, `showSelectToolAssembly`,
`showEditToolAssembly`, `showGetToolRecommendation`, `showGetCuttingData`. `SandvikIntegrationEventArgs`: `action`,
`contextObject`. Nothing label-like. (Header comment says the actions are "by convention with Sandvik".)

## 3. Is there a declarative dialog resource?

No for the dialog. `find` under CAM360 and Contents for *.ui/*.qss/*.rcc finds nothing relevant; Qt .qm files in
`Contents/Resources/translations` are Qt's own (qt_*, qtdeclarative_*, ...), unrelated. Parameter definitions
(titles, tooltips) are C++ in libIronCore10.

Closest editable thing, ordering only: `$C/Data/customstrategy/metaparameters_mw.json` (lines 43-46 and 124) and
`metaparameters_lemoine.json` (lines 46-49, 139, 714-717, 807) list the slot names in the Tool group:
`"group_tool", "sandvik_tool_params", "sandvik_select_assembly", "sandvik_get_tool_recommendation",
"sandvik_edit_assembly", ...` and `"sandvik_get_cutting_data"` in the feeds list. These govern parameter membership/order for
ModuleWorks/Lemoine custom strategies only; they carry no label text and built-in strategies do not read them.
`metaparameters.json` and `metaparameters_tabs.json` do not mention sandvik.

## 4. Alternatives for custom buttons in or over the native dialog

(a) Text commands. Strings seen in NaNeuCAMUI10 (unit tests): `Commands.Start IronEditOperation Strategy int::-1`,
`Commands.Start IronStrategy_<name> Strategy int::<n>` (pocket2d, drill, face, ...), `NaNeuCAMUI.GenerateToolpathCmd
[jobFileOnly]`, `NaNeuCAMUI.DeleteCmd`, `NaNeuCAMUI.DuplicateCmd`, `NaNeuCAMUI.NcProgramCmd`. These start/drive
commands; I found no text command that sets a dialog input label or adds an input. Native command ids relevant here:
`IronEditOperation` (edit dialog), `IronStrategy_*` (create dialog per strategy).
(b) Qt from Python: none. `Api/Python/packages` holds only `adsk`; `Frameworks/Python.framework/Versions/3.14/lib/python3.14/site-packages`
holds only `README.txt` and `speedtest.py`. No PySide/PyQt/shiboken. BUT Fusion's own Qt frameworks export the C++ symbols
(`Frameworks/QtWidgets.framework/.../QtWidgets`: `QApplication::allWidgets()`, `QWidget::hide/setVisible`,
`QAbstractButton::setText`, `QLabel::setText`; QtCore: `QObject::objectName`, `QString::fromUtf8`), and the main executable
has `disable-library-validation` (and `get-task-allow`, `disable-executable-page-protection`) entitlements, so a
ctypes-based widget walk (find `brandingLabel` / `m_placeholderButton1..3` by objectName, setText/hide) is technically
possible. INFERRED, untested; must run on the main thread, after `buildWidget` ran, and be re-applied each time the dialog is built.
(c) Command reachability. `adsk.core.UserInterface.activeCommand` (str id of the running command),
`UserInterface.commandStarting` / `commandCreated` / `commandTerminated` (ApplicationCommandEvent; args:
`commandId`, `commandDefinition`, `isCanceled`) are documented as app-wide, so an add-in can learn when the edit/create
operation dialog opens (timing hook for any patch). `CommandDefinitions` "includes ... the native commands";
`CommandDefinition.isNative` exists, so `commandDefinitions.itemById('IronEditOperation')` is likely valid. Whether
`commandCreated` on a native definition fires for add-ins and whether `Command.commandInputs` exposes the CAM widget
inputs (a custom `WidgetCommandInput` subclass here) is NOT documented; assume no.

## 5. CoroPlus bundle

`$BUNDLE/Contents/integration/sandvikIntegration.py` lines 41-45 only set the five flags
(`enableToolLibrary` and operation/setup type and strategy not in `unsupportedStrategies`) and the click handler. The
`localization/base.pot` and `.po/.mo` files contain no button labels or "Powered by"; the .mo has "Select assembly",
"Get cutting data", "Failed to open select assembly palette" (its own palette titles/errors). No channel from the add-in
locale files to the native button text exists. `grep` of the whole bundle for "Select Assembly|Get Cutting Data|Powered by"
returns nothing.

## 6. Options, ranked (supported to hacky)

1. Supported (do this regardless): keep using the slots; put the real feature name in the dialog our add-in opens
   (palette/message title) and in `setStockMaterialText` for the material row. Cannot change: button text, caption.
2. Runtime message override via Fusion's exported LocaleRegistry (recommended hack). INFERRED chain, from libIronUtils10
   exports: `Iron::LocaleRegistry::get()`; `registerMessage(string_view key, string_view ctx)` returns the EXISTING
   `LocalizedMessage` (4-byte uint id) when the key is already registered (it calls `getRegisteredMessage` first, 0x7919c);
   `getCurrentLocale()`; `Locale::registerLocalizedMessage(LocalizedMessage, wstring_view)` (wchar_t is 4 bytes). Lookup is
   `getLocalizedMessage(id)`: current locale first, then English baseline, evaluated lazily (the caption ctor calls
   `LocalizedMessage::c_str()` each time). Plan: via ctypes `CDLL('$C/libIronUtils10.dylib')`, call the mangled names, register
   "Update from library" for key `Select Assembly...`, "Save preset" for `Get Tool Recommendation`/`Get Cutting Data`,
   and a blank/space (or "") for `Powered by CoroPlus%1`, plus replace the `Opens the Sandvik dialog for ...` tooltips.
   Reliability: survives Fusion updates as long as those mangled names and the ABI stay (they changed rarely; add a guard
   that logs and disables itself on symbol/lookup failure). Risks: calling convention mistakes crash Fusion (string_view = 2
   registers, id passed in a 32-bit register on arm64; x86_64 differs); the original key must match exactly including "...".
   Blank caption leaves an empty row (QLabel with a space); then optionally hide it via (b) below. No install modification,
   no signing impact. Cannot do: per-dialog/per-operation different text (the message is global, and the same string
   serves every dialog; also changes any other place that string is used); cannot add extra buttons beyond the 5 slots.
3. Qt walk via ctypes (cosmetic layer): on `commandCreated` for `IronEditOperation`/`IronStrategy_*`, `QApplication::allWidgets()`,
   match `objectName` `brandingLabel` -> `QWidget::hide`, `m_placeholderButtonN` -> `QAbstractButton::setText`. Click routing
   is by action string so it keeps working. Reliability: lower than 2 (object names and timing are implementation details,
   widgets are rebuilt per dialog, need to run after buildWidget, main thread, QList return by value via ctypes sret).
   Same crash risk. Gives per-button text and hiding the caption precisely. Use as fallback only.
4. Binary patch of the dylib strings (most hacky, not recommended): overwrite the literals at the offsets in section 1 with
   same-or-shorter text (NUL-padded; "Select Assembly..." has 18 bytes, "Powered by CoroPlus%1" 21; keep `%1` or the
   arg is dropped). Both fat slices. Then re-sign: `codesign -f -s -` on the dylib works because the app has
   `com.apple.security.cs.disable-library-validation`; the modified page hashes otherwise fail on arm64. Risks: the next webdeploy
   update (new hash dir) silently drops it; also changes the key string, so the XML translations for that key stop matching;
   altering Autodesk files under the install is an integrity/support issue; the launcher may re-verify. Cannot fix
   without a rebuilt dylib each Fusion release (offsets move).
5. Edit `Data/Translations/<lang>.xml`: only reaches non-English UI languages and only keys that exist. Useless for English.

Still impossible by any route found: more than the 5 native slots, different text per operation type, or an
officially supported way to remove "Powered by CoroPlus" (it is unconditional UI built by `Ui_SandvikIntegrationCommandInput`).
Suggested next step: one scratch-doc live test of option 2 (override `Get Cutting Data`, open an Operation dialog, confirm
button text changes, confirm clicks still arrive as `getCuttingData`).

## Live probe of option 2 (2026-10-18, Insider build, arm64)

Calling `libIronUtils10.dylib` from Fusion's Python through ctypes (dlsym names WITHOUT the Mach-O
leading underscore, e.g. `_ZN4Iron14LocaleRegistry3getEv`):
- `Iron::LocaleRegistry::get()` returns a live pointer (0x79cd324000); `getCurrentLocale()` on it
  returns a Locale pointer. Fusion stayed stable.
- `getRegisteredMessage(string_view)` returned 0 for "Get Cutting Data", "Select Assembly...",
  "Powered by CoroPlus%1" and a nonsense key alike; `registerMessage(key, text)` returned a
  stack-looking value (0x16fc4c900) for every call - the signs of a struct returned through
  memory (sret / hidden x8 pointer) that a blind ctypes prototype does not supply. No header for
  LocaleRegistry ships in `Libraries/Neutron/CPP/include`, so the exact return types are unknown.
- Continuing blind risks writing a result through an undefined pointer (memory corruption, a
  later crash). A safe continuation needs the real signatures from disassembly (otool -tv on the
  two functions, read the prologue for x8 use) before another call is made. Paused here.

## Decision and patcher (2026-10-19)

The owner chose option 4 after a Fusion update (pre-production 709ef58f, 2706.1.14): the runtime
override (option 2) stays parked after its probe crashed Fusion. `commands/updateTools/dialog_labels.py`
holds the replacement table and the byte rewrite; `dev/patch_dialog_labels.py status|apply|restore`
runs it by hand. Facts measured on 709ef58f:

- The literals sit at the same libIronCore10 offsets as on 5503b0b9; NaNeuCAMUI10's moved by 0x30.
  The patcher searches for whole NUL-terminated strings, so offsets do not matter.
- Replacements (must fit the original length; strings are packed): "Select Assembly..." ->
  "Update Tool...", "Get Cutting Data" -> "Save Preset", "Powered by CoroPlus%1" and the uic
  default "Powered by CoroPlus(R)" -> "Tool Sync" (no %1: QString::arg leaves the text as is),
  the two tooltips -> "Opens Update Tool from Library." / "Opens Save Preset for this operation."
- 18 literals rewritten across the three dylibs (8 / 4 / 6, both fat slices). `codesign -f -s -`
  re-signs each (adhoc, flags=0x2); the files shrink by the Developer ID signature blob. Originals
  kept beside them as `*.fe-original`.
- The webdeploy streamer registry (`meta/registry`, SQLite) records only a package checksum per
  file, no per-file hash. Each update installs a new build folder, so the patch is per build.
- Fusion launched on the patched build and mapped the patched inodes (lsof); the add-in loaded.
- The `sandvik_*` slots are not in `Operation.parameters` (447 rows, none match), so the API
  cannot read the titles back; only the open dialog shows them.
- Seen live (2026-10-19, two dialog captures): with NUL padding the buttons read "Update Tool...",
  then four boxes, and "Save Preset" then five - Fusion registers each label with its compiled
  length, so the padding is part of the text. The caption "Tool Sync" was clean (c_str path).
  With space padding (6a005d2) the buttons read "Update Tool..." and "Save Preset", caption
  "Tool Sync" above each, in both the Tool and Feed & Speed groups.
- Final labels seen live (0323b02): "Update Tool" and "Save Preset", the caption row blank (a
  whole string of spaces; the row keeps its height, a few pixels above each button).
