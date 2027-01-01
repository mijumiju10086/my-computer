package com.pivotlink.tablet;

final class CmdTask {
    final String url;
    final String token;
    String body;
    final boolean isMove;
    final boolean isCritical;
    double dx;
    double dy;

    CmdTask(String url, String token, String body, boolean isMove, boolean isCritical, double dx, double dy) {
        this.url = url;
        this.token = token;
        this.body = body;
        this.isMove = isMove;
        this.isCritical = isCritical;
        this.dx = dx;
        this.dy = dy;
    }
}
