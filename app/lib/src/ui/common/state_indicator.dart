import 'package:flutter/widgets.dart';

import '../../data/models/session_state.dart';

class StateIndicator extends StatelessWidget {
  final SessionState state;
  final double size;
  final bool dim;
  const StateIndicator({
    super.key,
    required this.state,
    this.size = 12,
    this.dim = false,
  });

  @override
  Widget build(BuildContext context) {
    final fill = dim ? state.color.withValues(alpha: 0.5) : state.color;
    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(
        color: fill,
        shape: BoxShape.circle,
        boxShadow: dim
            ? null
            : [
                BoxShadow(
                  color: state.color.withValues(alpha: 0.4),
                  blurRadius: 4,
                  spreadRadius: 0.5,
                ),
              ],
      ),
    );
  }
}
