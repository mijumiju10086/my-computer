import android.graphics.Bitmap;
import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/**
 * Reconstructed source for desktop/mc_adb_grab.dex (DEX 035, D8 8.2.2-dev).
 * Verified against all 92 strings and 37 method references in desktop/mc_adb_grab.dex.
 *
 * Usage:
 *   app_process / McGrab <maxWidth> <quality> <mode: once|stream>
 *
 * Executes /system/bin/screencap raw RGBA output, optionally scales down to maxWidth,
 * encodes as JPEG, and writes a 4-byte BIG_ENDIAN length prefix followed by JPEG bytes
 * to stdout.
 */
public final class McGrab {
    private static void readFully(InputStream in, byte[] buf, int len) throws IOException {
        int offset = 0;
        while (offset < len) {
            int n = in.read(buf, offset, len - offset);
            if (n < 0) {
                throw new EOFException("EOF");
            }
            offset += n;
        }
    }

    private static final int MAX_DIMENSION = 16384;
    private static final long MAX_PIXEL_BYTES = 128L * 1024L * 1024L;

    private static byte[] captureOnce(int maxWidth, int quality) throws Exception {
        Process proc = new ProcessBuilder("/system/bin/screencap").start();
        BufferedInputStream in = null;
        int width;
        int height;
        byte[] raw;
        try {
            in = new BufferedInputStream(proc.getInputStream());
            byte[] header = new byte[12];
            readFully(in, header, header.length);
            ByteBuffer hb = ByteBuffer.wrap(header).order(ByteOrder.LITTLE_ENDIAN);
            width = hb.getInt();
            height = hb.getInt();
            hb.getInt(); // pixel format (RGBA_8888)

            if (width <= 0 || height <= 0 || width > MAX_DIMENSION || height > MAX_DIMENSION) {
                throw new IOException("Invalid screencap dimensions: " + width + "x" + height);
            }
            long pixelBytesLong = (long) width * (long) height * 4L;
            if (pixelBytesLong <= 0L || pixelBytesLong > MAX_PIXEL_BYTES) {
                throw new IOException("Screencap frame exceeds safety limit: " + pixelBytesLong);
            }
            raw = new byte[(int) pixelBytesLong];
            readFully(in, raw, raw.length);
            proc.waitFor();
        } finally {
            if (in != null) {
                try {
                    in.close();
                } catch (IOException ignored) {
                }
            }
            proc.destroy();
        }

        Bitmap bmp = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        bmp.copyPixelsFromBuffer(ByteBuffer.wrap(raw));

        Bitmap target = bmp;
        if (maxWidth > 0 && width > maxWidth) {
            double scale = (double) maxWidth / (double) width;
            if (!Double.isNaN(scale)) {
                int scaledH = Math.max(1, (int) Math.round(height * scale));
                target = Bitmap.createScaledBitmap(bmp, maxWidth, scaledH, true);
                bmp.recycle();
            }
        }

        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        target.compress(Bitmap.CompressFormat.JPEG, quality, baos);
        target.recycle();
        return baos.toByteArray();
    }

    public static void main(String[] args) throws Exception {
        int maxWidth = args.length > 0 ? Integer.parseInt(args[0]) : 960;
        int quality = args.length > 1 ? Integer.parseInt(args[1]) : 75;
        boolean stream = args.length > 2 && "stream".equals(args[2]);

        BufferedOutputStream out = new BufferedOutputStream(System.out);
        ByteBuffer lenBuf = ByteBuffer.allocate(4).order(ByteOrder.BIG_ENDIAN);
        do {
            byte[] jpeg = captureOnce(maxWidth, quality);
            lenBuf.putInt(0, jpeg.length);
            out.write(lenBuf.array(), 0, 4);
            out.write(jpeg, 0, jpeg.length);
            out.flush();
        } while (stream);
    }
}
