# Adding buttons to Fusion's native operation dialog: the hidden SandvikIntegration API

Read-only investigation of Sandvik's CoroPlus add-in (`~/Library/Application Support/Autodesk/
ApplicationPlugins/CoroPlus.bundle/Contents`, v1.2.2) and the installed Fusion API stubs
(`<Fusion.app>/Contents/Api/Python/packages/adsk/cam.py` ~16798-16916; C++ headers under
`Contents/Libraries/Neutron/CPP/include/Cam/SandvikIntegration/`). 2026-10-18. Behaviour described,
no Sandvik code reproduced.

## What it is

Fusion ships a hidden, vendor-specific API: `adsk.cam.SandvikIntegration`. It lets an add-in switch
on up to five FIXED buttons that Fusion itself draws in the native Setup / Operation dialogs, and
receive a click callback. It is not a general dialog-extension mechanism: no custom labels, icons or
placement, and the headers say "hidden and not officially supported". No manifest keys, text
commands or commandCreated tricks are involved.

## The API surface

- `si = adsk.cam.SandvikIntegration.get()`; events `si.preIntegrationEvent`, `si.integrationEvent`.
- Pre-event (fires just before a Setup/Operation dialog opens, create or edit): handler base
  `adsk.cam.SandvikPreIntegrationEventHandler`, args `adsk.cam.SandvikPreIntegrationEventArgs`
  with `contextObject` (the Setup or Operation) and five booleans, all False by default:
  `showSetMaterial` (Setup dialog), `showSelectToolAssembly`, `showEditToolAssembly`,
  `showGetToolRecommendation`, `showGetCuttingData` (Operation dialog).
- Click event: handler base `adsk.cam.SandvikIntegrationEventHandler`, args
  `adsk.cam.SandvikIntegrationEventArgs` with `action` in `"selectAssembly"`, `"editAssembly"`,
  `"getToolRecommendation"`, `"getCuttingData"`, `"setMaterial"` and the same `contextObject`.
  Nothing is returned to Fusion; the add-in acts on the object itself.
- Handlers must be kept alive (module-level references). CoroPlus never removes its handlers;
  a clean add-in calls `.remove()` in stop().
- `SandvikIntegration.settings` is a hidden per-user string preference store (unused by CoroPlus).
- Setup stock material: `getStockMaterialId/Text(setup)`, `setStockMaterialId/Text(setup, ...)`.

## How CoroPlus uses the slots

- Pre-event: flags on when its own "enable" setting is on; `showSetMaterial` for Setups; the other
  four for Operations whose `operation.strategy` is not in its unsupported list (mostly turning
  strategies and profile2d).
- Click: opens a docked palette (`useNewWebBrowser=True`, `PaletteDockStateRight`, one fixed id
  recreated each time) on a remote SPA; the page answers via `incomingFromHTML` with a base64 zip
  holding `fusion360.json`.
- Tool swap: `operation.toolJson = <full tool JSON>` (imports the tool into
  `cam.documentToolLibrary`; the stub says the property is unsupported: "API user should use
  tool-property with dedicated tool-object"). Current Fusion no longer auto-selects the imported
  tool, so CoroPlus records `documentToolLibrary.count` before and, if it grew, sets
  `operation.tool = docLib.item(count - 1)`.
- Cutting data: merges returned presets into the tool JSON `start-values.presets` (duplicate names
  get " (2)") and re-assigns `operation.toolJson`.
- No entitlement check in the add-in; licensing lives in the remote web app. Button labels are
  Fusion's own (nothing to localise); CoroPlus localises only its own strings with gettext.

## Reuse for Fusion-Essentials

- Claim `showSelectToolAssembly` ("Pull latest tool from library") and `showGetCuttingData` ("Push
  preset / tool to library") for Operations; the callback opens the Tool Sync palette scoped to that
  operation. The user sees Sandvik's slot wording; placement is Fusion's.
- Wrap every call in try/except: the family is hidden and may disappear in a Fusion update.
- Open questions to settle live: where each button is drawn and its text; whether two add-ins can
  share a slot (both pre-handlers run; the click action strings are shared, so a handler must not act
  blindly on every "selectAssembly"); whether an open dialog has to be reopened to show the buttons.

## Files for re-checking

- CoroPlus: `integration/sandvikIntegration.py` (the hook), `CoroPlus.py` (startup),
  `integration/on*.py`, `uiPaletteHelper.py`, `uiEventHandlers.py`, `webserver/webserver.py`
  (localhost JSON server for the machine-mapping feature only), `state/state.json`.
- Fusion: `Api/Python/packages/adsk/cam.py` 16798-16916, 26190-26202, 26539;
  `Libraries/Neutron/CPP/include/Cam/SandvikIntegration/SandvikIntegration.h`,
  `SandvikIntegrationEvents.h`.
