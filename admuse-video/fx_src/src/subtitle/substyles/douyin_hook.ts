import {FEED, INK, type SubStyle} from './base';

export const STYLE:SubStyle={
  ...FEED,padding:'0',sw:4,shadow:'-0.055em 0.055em 0 #00D6D9, 0.055em 0.055em 0 #FF315C',
  glow:'drop-shadow(0 0.055em 0.045em rgba(0,0,0,.85))',
  hl:()=>'#FFEB36',pop:1.16,
  eGrad:'linear-gradient(180deg,#FFF88A 0%,#FFEB36 50%,#FFB300 100%)',
  eStrokes:[[INK,2.5]],
};
