"""Add-in Manager: reload running add-ins, and clean up the Scripts and Add-Ins list.

Split so the classification logic - what an entry IS and what "remove" means for it - is testable
without Fusion, while the actions that stop/run/unlink live add-ins stay in the adsk layer.

    classify.py     (pure) what each list entry is (user-added / default-folder / bundle / internal /
                    sample) and therefore what removing it actually does. Robust against Fusion's
                    unreliable 'location' field by also looking at the path.
    entry.py     (*) the command + palette, and the Fusion-side reload / disable / unlink actions
    reload.py    (*) the stop -> purge-modules -> run sequence for one or many add-ins

Why classification matters: unlinking a user-added path is a clean permanent removal, but unlinking
a default-folder add-in is futile - Fusion rescans that folder at startup and re-adds it. The UI has
to say which is which, so classify.py is the source of that truth.
"""
