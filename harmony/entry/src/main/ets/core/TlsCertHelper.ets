import { cryptoFramework } from '@kit.CryptoArchitectureKit';
import { fileIo } from '@kit.CoreFileKit';
import { util } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkTLS';

export interface TlsCertBundle {
  keyPem: string;
  certPem: string;
  certSha256: string;
}

function concatUint8(parts: Uint8Array[]): Uint8Array {
  let total: number = 0;
  for (let i = 0; i < parts.length; i++) {
    total += parts[i].length;
  }
  const out: Uint8Array = new Uint8Array(total);
  let offset: number = 0;
  for (let i = 0; i < parts.length; i++) {
    out.set(parts[i], offset);
    offset += parts[i].length;
  }
  return out;
}

function derLen(n: number): Uint8Array {
  if (n < 128) {
    return new Uint8Array([n]);
  }
  if (n < 256) {
    return new Uint8Array([0x81, n]);
  }
  return new Uint8Array([0x82, (n >> 8) & 0xff, n & 0xff]);
}

function derTag(tag: number, body: Uint8Array): Uint8Array {
  return concatUint8([new Uint8Array([tag]), derLen(body.length), body]);
}

function derSeq(parts: Uint8Array[]): Uint8Array {
  return derTag(0x30, concatUint8(parts));
}

function derSet(parts: Uint8Array[]): Uint8Array {
  return derTag(0x31, concatUint8(parts));
}

function derInteger(raw: Uint8Array): Uint8Array {
  let start: number = 0;
  while (start < raw.length - 1 && raw[start] === 0) {
    start++;
  }
  const sliced: Uint8Array = raw.slice(start);
  if ((sliced[0] & 0x80) !== 0) {
    return derTag(0x02, concatUint8([new Uint8Array([0x00]), sliced]));
  }
  return derTag(0x02, sliced);
}

function derBitString(raw: Uint8Array): Uint8Array {
  return derTag(0x03, concatUint8([new Uint8Array([0x00]), raw]));
}

function derOctetString(raw: Uint8Array): Uint8Array {
  return derTag(0x04, raw);
}

function derOid(bytes: number[]): Uint8Array {
  return derTag(0x06, new Uint8Array(bytes));
}

function asciiBytes(s: string): Uint8Array {
  const out: Uint8Array = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) {
    out[i] = s.charCodeAt(i) & 0x7f;
  }
  return out;
}

function toPem(label: string, der: Uint8Array): string {
  const b64: util.Base64Helper = new util.Base64Helper();
  const raw: string = b64.encodeToStringSync(der);
  const lines: string[] = [`-----BEGIN ${label}-----`];
  for (let i = 0; i < raw.length; i += 64) {
    lines.push(raw.substring(i, Math.min(i + 64, raw.length)));
  }
  lines.push(`-----END ${label}-----`);
  return lines.join('\n') + '\n';
}

function pemToDer(pem: string): Uint8Array | null {
  try {
    const cleaned: string = pem
      .replace(/-----BEGIN [A-Z0-9 ]+-----/g, '')
      .replace(/-----END [A-Z0-9 ]+-----/g, '')
      .replace(/\s+/g, '');
    if (cleaned.length < 32) {
      return null;
    }
    const b64: util.Base64Helper = new util.Base64Helper();
    return b64.decodeSync(cleaned);
  } catch (_e) {
    return null;
  }
}

async function sha256HexBytes(data: Uint8Array): Promise<string> {
  const md: cryptoFramework.Md = cryptoFramework.createMd('SHA256');
  await md.update({ data: data });
  const digest: cryptoFramework.DataBlob = await md.digest();
  let hex: string = '';
  for (let i = 0; i < digest.data.length; i++) {
    hex += digest.data[i].toString(16).padStart(2, '0');
  }
  return hex;
}

function readTextSafe(path: string): string {
  try {
    if (!fileIo.accessSync(path)) {
      return '';
    }
    return fileIo.readTextSync(path);
  } catch (_e) {
    return '';
  }
}

function writeTextAtomic(path: string, content: string): void {
  const tmp: string = `${path}.tmp`;
  const f: fileIo.File = fileIo.openSync(
    tmp,
    fileIo.OpenMode.CREATE | fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC
  );
  try {
    fileIo.writeSync(f.fd, content);
  } finally {
    fileIo.closeSync(f.fd);
  }
  fileIo.renameSync(tmp, path);
}

/**
 * Load or generate a persistent ECDSA P-256 self-signed X.509 v3 certificate
 * for HarmonyOS LAN TLSSocketServer (ports 19815/19816).
 */
export async function ensureSelfSignedTlsCert(filesDir: string): Promise<TlsCertBundle | null> {
  const keyPath: string = `${filesDir}/pivotlink_tls_key.pem`;
  const certPath: string = `${filesDir}/pivotlink_tls_cert.pem`;

  const existingKey: string = readTextSafe(keyPath);
  const existingCert: string = readTextSafe(certPath);
  if (existingKey.includes('BEGIN PRIVATE KEY') && existingCert.includes('BEGIN CERTIFICATE')) {
    const der: Uint8Array | null = pemToDer(existingCert);
    if (der !== null && der.length > 64) {
      const fp: string = await sha256HexBytes(der);
      if (fp.length === 64) {
        return { keyPem: existingKey, certPem: existingCert, certSha256: fp };
      }
    }
  }

  try {
    const gen: cryptoFramework.AsyKeyGenerator = cryptoFramework.createAsyKeyGenerator('ECC256');
    const keyPair: cryptoFramework.KeyPair = await gen.generateKeyPair();
    const pubSpki: Uint8Array = keyPair.pubKey.getEncoded().data;
    const priPkcs8: Uint8Array = keyPair.priKey.getEncoded().data;

    const rand: cryptoFramework.Random = cryptoFramework.createRandom();
    const serialBlob: cryptoFramework.DataBlob = rand.generateRandomSync(8);
    const serialBytes: Uint8Array = new Uint8Array(serialBlob.data);
    serialBytes[0] = (serialBytes[0] & 0x7f) | 0x40;

    // ecdsa-with-SHA256 (1.2.840.10045.4.3.2)
    const ecdsaSha256AlgId: Uint8Array = derSeq([
      derOid([0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x02])
    ]);
    // CN=MyComputer-Harmony (2.5.4.3)
    const cnName: Uint8Array = derSeq([
      derSet([
        derSeq([
          derOid([0x55, 0x04, 0x03]),
          derTag(0x0c, asciiBytes('MyComputer-Harmony'))
        ])
      ])
    ]);
    const validity: Uint8Array = derSeq([
      derTag(0x17, asciiBytes('250101000000Z')),
      derTag(0x17, asciiBytes('360101000000Z'))
    ]);
    // BasicConstraints (2.5.29.19, CA=false) + ExtendedKeyUsage (2.5.29.37, serverAuth 1.3.6.1.5.5.7.3.1)
    const extBasic: Uint8Array = derSeq([
      derOid([0x55, 0x1d, 0x13]),
      derOctetString(derSeq([]))
    ]);
    const extEku: Uint8Array = derSeq([
      derOid([0x55, 0x1d, 0x25]),
      derOctetString(derSeq([derOid([0x2b, 0x06, 0x01, 0x05, 0x05, 0x07, 0x03, 0x01])]))
    ]);
    const extensions: Uint8Array = derTag(0xa3, derSeq([extBasic, extEku]));

    const tbsDer: Uint8Array = derSeq([
      derTag(0xa0, derInteger(new Uint8Array([2]))), // v3
      derInteger(serialBytes),
      ecdsaSha256AlgId,
      cnName,
      validity,
      cnName,
      pubSpki,
      extensions
    ]);

    const signer: cryptoFramework.Sign = cryptoFramework.createSign('ECC256|SHA256');
    await signer.init(keyPair.priKey);
    const sigBlob: cryptoFramework.DataBlob = await signer.sign({ data: tbsDer });
    const certDer: Uint8Array = derSeq([
      tbsDer,
      ecdsaSha256AlgId,
      derBitString(sigBlob.data)
    ]);

    const certSha256: string = await sha256HexBytes(certDer);
    const keyPem: string = toPem('PRIVATE KEY', priPkcs8);
    const certPem: string = toPem('CERTIFICATE', certDer);
    try {
      writeTextAtomic(keyPath, keyPem);
      writeTextAtomic(certPath, certPem);
    } catch (ioErr) {
      hilog.warn(DOMAIN, TAG, 'persist TLS PEM warning: %{public}s', String(ioErr));
    }
    return { keyPem: keyPem, certPem: certPem, certSha256: certSha256 };
  } catch (err) {
    hilog.error(DOMAIN, TAG, 'generateSelfSignedTlsCert failed: %{public}s', String(err));
    return null;
  }
}
