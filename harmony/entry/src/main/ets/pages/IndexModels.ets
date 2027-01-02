import { SharedFileItem } from '../core/LinkServer';

export interface PcKeyDef {
  label: string;
  vk: number;
  weight?: number;
  mod?: string;
}

export class BtnDragState {
  fingerId: number = -1;
  lastWinX: number = 0;
  lastWinY: number = 0;
  downTs: number = 0;
  movedDist: number = 0;
  accDx: number = 0;
  accDy: number = 0;
  lastMoveTs: number = 0;

  reset(): void {
    this.fingerId = -1;
    this.lastWinX = 0;
    this.lastWinY = 0;
    this.downTs = 0;
    this.movedDist = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.lastMoveTs = 0;
  }
}

export const PC_KB_ROW1: PcKeyDef[] = [
  { label: 'Esc', vk: 0x1B, weight: 1.2 },
  { label: '1', vk: 0x31 }, { label: '2', vk: 0x32 }, { label: '3', vk: 0x33 },
  { label: '4', vk: 0x34 }, { label: '5', vk: 0x35 }, { label: '6', vk: 0x36 },
  { label: '7', vk: 0x37 }, { label: '8', vk: 0x38 }, { label: '9', vk: 0x39 },
  { label: '0', vk: 0x30 }, { label: '-', vk: 0xBD },
  { label: '⌫', vk: 0x08, weight: 1.5 }
];

export const PC_KB_ROW2: PcKeyDef[] = [
  { label: 'Tab', vk: 0x09, weight: 1.3 },
  { label: 'Q', vk: 0x51 }, { label: 'W', vk: 0x57 }, { label: 'E', vk: 0x45 },
  { label: 'R', vk: 0x52 }, { label: 'T', vk: 0x54 }, { label: 'Y', vk: 0x59 },
  { label: 'U', vk: 0x55 }, { label: 'I', vk: 0x49 }, { label: 'O', vk: 0x4F },
  { label: 'P', vk: 0x50 }, { label: '[', vk: 0xDB }, { label: ']', vk: 0xDD }
];

export const PC_KB_ROW3: PcKeyDef[] = [
  { label: '中/英', vk: 0x10, weight: 1.5 },
  { label: 'A', vk: 0x41 }, { label: 'S', vk: 0x53 }, { label: 'D', vk: 0x44 },
  { label: 'F', vk: 0x46 }, { label: 'G', vk: 0x47 }, { label: 'H', vk: 0x48 },
  { label: 'J', vk: 0x4A }, { label: 'K', vk: 0x4B }, { label: 'L', vk: 0x4C },
  { label: ';', vk: 0xBA }, { label: '\'', vk: 0xDE },
  { label: '回车', vk: 0x0D, weight: 1.6 }
];

export const PC_KB_ROW4: PcKeyDef[] = [
  { label: 'Shift', vk: 0, weight: 1.6, mod: 'shift' },
  { label: 'Z', vk: 0x5A }, { label: 'X', vk: 0x58 }, { label: 'C', vk: 0x43 },
  { label: 'V', vk: 0x56 }, { label: 'B', vk: 0x42 }, { label: 'N', vk: 0x4E },
  { label: 'M', vk: 0x4D }, { label: ',', vk: 0xBC }, { label: '.', vk: 0xBE },
  { label: '/', vk: 0xBF }, { label: '↑', vk: 0x26, weight: 1.2 }
];

export const PC_KB_ROW5: PcKeyDef[] = [
  { label: 'Ctrl', vk: 0, weight: 1.4, mod: 'ctrl' },
  { label: 'Win', vk: 0, weight: 1.1, mod: 'win' },
  { label: 'Alt', vk: 0, weight: 1.1, mod: 'alt' },
  { label: '空 格', vk: 0x20, weight: 5.4 },
  { label: '←', vk: 0x25, weight: 1.1 },
  { label: '↓', vk: 0x28, weight: 1.1 },
  { label: '→', vk: 0x27, weight: 1.1 }
];

export interface HarmonyPairResp {
  ok?: boolean;
  token?: string;
  device?: string;
  error?: string;
  tlsPort?: number;
  tlsCtrlPort?: number;
  tlsCertSha256?: string;
  tlsRequired?: boolean;
}

export interface HarmonyClipResp {
  ok?: boolean;
  text?: string;
  error?: string;
}

export interface HarmonyFilesResp {
  ok?: boolean;
  files?: SharedFileItem[];
  error?: string;
}
