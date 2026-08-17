/// Window-layout preset picker. A small modal for saving the whole fleet's
/// current window arrangement as a named preset and snapping every window back
/// to a saved one. Opened by the app shortcut (⌘L / Ctrl+Shift+L) from both the
/// launch screen and a running terminal.
///
/// It is deliberately decoupled from `BrokerClient`: the caller passes the four
/// broker HTTP calls as callbacks, so the same widget serves the launch screen
/// (which has no registered pane) and the terminal screen (which does).
library;

import 'package:flutter/material.dart';

typedef LayoutList = Future<Map<String, dynamic>> Function();

/// Returns the broker's JSON response (with fleet counts), or null on failure.
typedef LayoutAction = Future<Map<String, dynamic>?> Function(String name);

Future<void> showLayoutPicker(
  BuildContext context, {
  required LayoutList list,
  required LayoutAction save,
  required LayoutAction apply,
  required LayoutAction remove,
}) {
  return showDialog<void>(
    context: context,
    builder: (ctx) => _LayoutPickerDialog(
      list: list,
      save: save,
      apply: apply,
      remove: remove,
    ),
  );
}

class _LayoutPickerDialog extends StatefulWidget {
  final LayoutList list;
  final LayoutAction save;
  final LayoutAction apply;
  final LayoutAction remove;
  const _LayoutPickerDialog({
    required this.list,
    required this.save,
    required this.apply,
    required this.remove,
  });

  @override
  State<_LayoutPickerDialog> createState() => _LayoutPickerDialogState();
}

class _LayoutPickerDialogState extends State<_LayoutPickerDialog> {
  final _nameCtrl = TextEditingController();
  List<String> _presets = const [];
  String? _active;
  bool _loading = true;
  bool _busy = false;
  String? _status;

  @override
  void initState() {
    super.initState();
    _reload();
  }

  @override
  void dispose() {
    _nameCtrl.dispose();
    super.dispose();
  }

  Future<void> _reload() async {
    setState(() => _loading = true);
    final res = await widget.list();
    if (!mounted) return;
    setState(() {
      _presets = ((res['presets'] as List?) ?? const [])
          .map((e) => e.toString())
          .toList();
      _active = res['active'] as String?;
      _loading = false;
    });
  }

  Future<void> _doSave() async {
    final name = _nameCtrl.text.trim();
    if (name.isEmpty || _busy) return;
    setState(() {
      _busy = true;
      _status = 'Saving “$name”…';
    });
    final res = await widget.save(name);
    if (!mounted) return;
    _nameCtrl.clear();
    setState(() {
      _busy = false;
      if (res == null) {
        _status = 'Save failed.';
      } else {
        // Surface the fan-out counts: captured < live means some windows didn't
        // reply (stale binary / mid-relaunch / wedged) — the usual reason a
        // save "only grabbed one window".
        final saved = res['saved'] ?? 0;
        final seen = res['panes_seen'] ?? 0;
        _status = 'Saved “$name” — captured $saved of $seen live window(s).';
      }
    });
    await _reload();
  }

  Future<void> _doApply(String name) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _status = 'Applying “$name”…';
    });
    final res = await widget.apply(name);
    if (!mounted) return;
    setState(() {
      _busy = false;
      if (res == null) {
        _status = 'Apply failed.';
      } else {
        // moved < saved-entries means some saved windows have no live pane
        // (killed / relaunched / stale binary) — the usual reason apply
        // "didn't move all the windows".
        final applied = res['applied'] ?? 0;
        final entries = res['entries'] ?? 0;
        final present = res['panes_present'] ?? 0;
        _status = 'Applied “$name” — moved $applied of $entries saved '
            'window(s); $present live.';
        _active = name;
      }
    });
  }

  Future<void> _doDelete(String name) async {
    if (_busy) return;
    setState(() => _busy = true);
    final res = await widget.remove(name);
    if (!mounted) return;
    setState(() {
      _busy = false;
      _status = res == null ? 'Delete failed.' : 'Deleted “$name”.';
    });
    await _reload();
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Window layouts'),
      content: SizedBox(
        width: 420,
        child: _loading
            ? const Padding(
                padding: EdgeInsets.all(24),
                child: Center(child: CircularProgressIndicator()),
              )
            : Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  // Save current arrangement.
                  Row(
                    children: [
                      Expanded(
                        child: TextField(
                          controller: _nameCtrl,
                          enabled: !_busy,
                          decoration: const InputDecoration(
                            labelText: 'Save current arrangement as…',
                            hintText: 'e.g. home, work',
                            isDense: true,
                          ),
                          onSubmitted: (_) => _doSave(),
                        ),
                      ),
                      const SizedBox(width: 8),
                      FilledButton(
                        onPressed: _busy ? null : _doSave,
                        child: const Text('Save'),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  const Divider(),
                  // Saved presets.
                  if (_presets.isEmpty)
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 16),
                      child: Text(
                        'No saved layouts yet. Arrange your windows, then save '
                        'this arrangement above.',
                        style: TextStyle(color: Colors.white70),
                      ),
                    )
                  else
                    ConstrainedBox(
                      constraints: const BoxConstraints(maxHeight: 260),
                      child: ListView.builder(
                        shrinkWrap: true,
                        itemCount: _presets.length,
                        itemBuilder: (ctx, i) {
                          final name = _presets[i];
                          final isActive = name == _active;
                          return ListTile(
                            dense: true,
                            contentPadding: EdgeInsets.zero,
                            title: Text(
                              name,
                              style: TextStyle(
                                fontWeight: isActive
                                    ? FontWeight.w700
                                    : FontWeight.w400,
                              ),
                            ),
                            subtitle: isActive
                                ? const Text('active',
                                    style: TextStyle(fontSize: 11))
                                : null,
                            trailing: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                TextButton(
                                  onPressed: _busy ? null : () => _doApply(name),
                                  child: const Text('Apply'),
                                ),
                                IconButton(
                                  tooltip: 'Delete',
                                  icon: const Icon(Icons.delete_outline,
                                      size: 20),
                                  onPressed:
                                      _busy ? null : () => _doDelete(name),
                                ),
                              ],
                            ),
                          );
                        },
                      ),
                    ),
                  if (_status != null) ...[
                    const SizedBox(height: 8),
                    Text(
                      _status!,
                      style: const TextStyle(
                          color: Colors.white70, fontSize: 12),
                    ),
                  ],
                ],
              ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('Close'),
        ),
      ],
    );
  }
}
