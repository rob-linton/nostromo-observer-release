import 'package:flutter/widgets.dart';
import 'package:macos_ui/macos_ui.dart';

class PromptLine extends StatelessWidget {
  final String? text;
  /// When true (fullscreen card), wrap the prompt across lines instead of
  /// truncating. When false (collapsed card), one-line ellipsis.
  final bool expanded;
  const PromptLine({super.key, required this.text, this.expanded = false});

  @override
  Widget build(BuildContext context) {
    final theme = MacosTheme.of(context);
    final display = text == null || text!.trim().isEmpty ? '(empty prompt)' : text!;
    final single = display.replaceAll(RegExp(r'\s+'), ' ').trim();
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 6, right: 6),
            child: Container(
              width: 4,
              height: 4,
              decoration: BoxDecoration(
                color: theme.typography.body.color?.withValues(alpha: 0.5),
                shape: BoxShape.circle,
              ),
            ),
          ),
          Expanded(
            child: expanded
                ? Text(
                    display,
                    softWrap: true,
                    style: theme.typography.body.copyWith(fontSize: 13),
                  )
                : MacosTooltip(
                    message: display,
                    child: Text(
                      single,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: theme.typography.body.copyWith(fontSize: 12),
                    ),
                  ),
          ),
        ],
      ),
    );
  }
}
