import 'dart:async';

import 'package:flutter/widgets.dart';
import 'package:macos_ui/macos_ui.dart';

/// "3 s", "12 m", "4 h", "2 d" relative-time label that auto-ticks every 10 s.
class RelativeTime extends StatefulWidget {
  final double epochSecs;
  final TextStyle? style;
  const RelativeTime({super.key, required this.epochSecs, this.style});

  @override
  State<RelativeTime> createState() => _RelativeTimeState();
}

class _RelativeTimeState extends State<RelativeTime> {
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _timer = Timer.periodic(const Duration(seconds: 10), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final label = _format(widget.epochSecs);
    final theme = MacosTheme.of(context);
    return Text(
      label,
      style: widget.style ??
          theme.typography.caption1.copyWith(
            color: theme.typography.caption1.color?.withValues(alpha: 0.7),
          ),
    );
  }

  static String _format(double epochSecs) {
    final now = DateTime.now().millisecondsSinceEpoch / 1000.0;
    final diff = (now - epochSecs).abs();
    if (diff < 1) return 'just now';
    if (diff < 60) return '${diff.round()}s';
    if (diff < 3600) return '${(diff / 60).round()}m';
    if (diff < 86400) return '${(diff / 3600).round()}h';
    return '${(diff / 86400).round()}d';
  }
}
