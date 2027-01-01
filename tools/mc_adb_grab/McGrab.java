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

    private static byte[] captureOnce(int maxWidth, int quality) throws Exception {
        Process proc = new ProcessBuilder("/system/bin/screencap").start();
        BufferedInputStream in = new BufferedInputStream(proc.getInputStream());
        byte[] header = new byte[12];
        readFully(in, header, header.length);
        ByteBuffer hb = ByteBuffer.wrap(header).order(ByteOrder.LITTLE_ENDIAN);
        int width = hb.getInt();
        int height = hb.getInt();
        hb.getInt(); // pixel format (RGBA_8888)

        int pixelBytes = width * height * 4;
        byte[] raw = new byte[pixelBytes];
        readFully(in, raw, raw.length);
        proc.waitFor();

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
