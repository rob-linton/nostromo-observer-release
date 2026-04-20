import 'package:flutter/widgets.dart';

import '../../data/models/session_state.dart';

class StateIndicator extends StatelessWidget {
  final SessionState state;
  final double size;
  const StateIndicator({super.key, required this.state, this.size = 12});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(
        color: state.color,
        shape: BoxShape.circle,
        boxShadow: [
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
