package com.pivotlink.tablet;

import java.net.URL;

final class LanUrlPolicy {
    private LanUrlPolicy() {}

    static boolean isAllowedLanHttpUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.isEmpty()) return false;
        try {
            URL u = new URL(rawUrl);
            String proto = u.getProtocol();
            if (!"http".equalsIgnoreCase(proto) && !"https".equalsIgnoreCase(proto)) return false;
            String host = u.getHost();
            if (host == null || host.isEmpty()) return false;
            String[] parts = host.split("\\.");
            if (parts.length != 4) return false;
            int[] oct = new int[4];
            for (int i = 0; i < 4; i++) {
                if (parts[i].isEmpty() || parts[i].length() > 3) return false;
                for (int j = 0; j < parts[i].length(); j++) {
                    char ch = parts[i].charAt(j);
                    if (ch < '0' || ch > '9') return false;
                }
                int v = Integer.parseInt(parts[i]);
                if (v < 0 || v > 255) return false;
                oct[i] = v;
            }
            if (oct[0] == 10) return true;
            if (oct[0] == 127 && oct[1] == 0 && oct[2] == 0 && oct[3] == 1) return true;
            if (oct[0] == 192 && oct[1] == 168) return true;
            if (oct[0] == 172 && oct[1] >= 16 && oct[1] <= 31) return true;
            return false;
        } catch (Exception ignored) {
            return false;
        }
    }
}
