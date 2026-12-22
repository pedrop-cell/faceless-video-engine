import {useEffect, useState} from 'react';
import {
  AbsoluteFill,
  Audio,
  OffthreadVideo,
  Sequence,
  continueRender,
  delayRender,
  interpolate,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {TransitionSeries, linearTiming} from '@remotion/transitions';
import {fade} from '@remotion/transitions/fade';

export type Line = {start: number; end: number; words: {text: string; start: number}[]};
export type Hook = {number: string; title: string; seconds: number};

export type ShortProps = {
  width: number;
  height: number;
  fps: number;
  durationSec: number;
  clips: string[];
  starts: number[]; // second at which each clip begins
  transitionSec: number;
  lines: Line[];
  hook: Hook | null;
  captions: {
    font: string;
    fontUrl: string | null;
    fontSize: number;
    hookSize: number;
    marginX: number;
    bottom: number;
    hookBottom: number;
    primary: string;
    highlight: string;
  };
  voice: string;
  music: string | null;
  musicVolume: number;
  logo: string | null;
  logoVolume: number;
};

export const defaultShortProps: ShortProps = {
  width: 1080,
  height: 1920,
  fps: 30,
  durationSec: 45,
  clips: [],
  starts: [],
  transitionSec: 0.35,
  lines: [],
  hook: null,
  captions: {
    font: 'Archivo ExtraBold', fontUrl: null, fontSize: 74, hookSize: 106,
    marginX: 80, bottom: 518, hookBottom: 557, primary: '#ffffff', highlight: '#ffc83c',
  },
  voice: '',
  music: null,
  musicVolume: 0.06,
  logo: null,
  logoVolume: 0.5,
};

type Look = ShortProps['captions'];

const SHADOW = '0 0.03em 0.05em rgba(12,16,20,0.9), 0 0.05em 0.35em rgba(12,16,20,0.75)';

const textStyle = (look: Look) => ({
  fontFamily: `'${look.font}', 'Arial Black', Arial, sans-serif`,
  textShadow: SHADOW,
  textWrap: 'balance' as const,
});

// the render must not start before the font is in, or the first frames use Arial
const useFont = (look: Look) => {
  const [handle] = useState(() => (look.fontUrl ? delayRender('caption font') : null));
  useEffect(() => {
    if (handle === null || !look.fontUrl) return;
    const face = new FontFace(look.font, `url(${staticFile(look.fontUrl)})`);
    face
      .load()
      .then((ready) => (document.fonts as unknown as Set<FontFace>).add(ready))
      .catch((e) => console.log('font not loaded', e))
      .finally(() => continueRender(handle));
  }, [handle, look.font, look.fontUrl]);
};

const Captions = ({lines, look}: {lines: Line[]; look: Look}) => {
  const t = useCurrentFrame() / useVideoConfig().fps;
  const line = lines.find((l) => t >= l.start && t < l.end);
  if (!line) return null;
  const current = line.words.reduce((found, w, i) => (t >= w.start ? i : found), 0);
  return (
    <AbsoluteFill
      style={{
        justifyContent: 'flex-end',
        padding: `0 ${look.marginX}px ${look.bottom}px`,
        opacity: interpolate(t - line.start, [0, 0.1], [0, 1], {extrapolateRight: 'clamp'}),
      }}
    >
      <div style={{...textStyle(look), fontSize: look.fontSize, lineHeight: 1.15, textAlign: 'center'}}>
        {line.words.map((w, i) => (
          <span key={i} style={{color: i === current ? look.highlight : look.primary}}>
            {w.text}
            {i < line.words.length - 1 ? ' ' : ''}
          </span>
        ))}
      </div>
    </AbsoluteFill>
  );
};

const HookCard = ({hook, look}: {hook: Hook; look: Look}) => {
  const t = useCurrentFrame() / useVideoConfig().fps;
  const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;
  if (t >= hook.seconds) return null;
  // the first frame is what the channel grid shows, so the card is there from frame 0
  const opacity = interpolate(t, [hook.seconds - 0.3, hook.seconds], [1, 0], clamp);
  const bar = interpolate(t, [0, 0.5], [0.35, 1], clamp);
  return (
    <AbsoluteFill
      style={{
        opacity,
        justifyContent: 'flex-end',
        padding: `0 ${look.marginX}px ${look.hookBottom}px`,
        background: 'linear-gradient(to top, rgba(12,16,20,0.92) 12%, rgba(12,16,20,0.55) 55%, rgba(12,16,20,0.1) 90%)',
      }}
    >
      <div style={{...textStyle(look), fontSize: look.hookSize, lineHeight: 1.05, color: '#ffffff'}}>
        {hook.number ? (
          <div style={{color: look.highlight, fontSize: '2.1em', lineHeight: 0.95}}>{hook.number}</div>
        ) : null}
        {hook.title}
      </div>
      <div
        style={{
          width: `${14 * bar}%`,
          height: 12,
          marginTop: look.hookSize * 0.35,
          backgroundColor: look.highlight,
        }}
      />
    </AbsoluteFill>
  );
};

export const ShortVideo = (props: ShortProps) => {
  const {fps} = useVideoConfig();
  useFont(props.captions);
  // from the absolute start of each clip, so rounding never drifts away from the voice
  const startOf = (i: number) => Math.round((i < props.starts.length ? props.starts[i] : props.durationSec) * fps);
  const transFrames = Math.max(1, Math.round(props.transitionSec * fps));

  const series: JSX.Element[] = [];
  props.clips.forEach((clip, i) => {
    const isLast = i === props.clips.length - 1;
    const clipFrames = Math.max(1, startOf(i + 1) - startOf(i)) + transFrames;
    series.push(
      <TransitionSeries.Sequence
        key={`clip-${i}`}
        // generous tail on the last clip so rounding never shows black
        durationInFrames={isLast ? clipFrames + fps : clipFrames}
      >
        <OffthreadVideo
          muted
          src={staticFile(clip)}
          style={{width: '100%', height: '100%', objectFit: 'cover'}}
        />
      </TransitionSeries.Sequence>
    );
    if (!isLast) {
      series.push(
        <TransitionSeries.Transition
          key={`trans-${i}`}
          presentation={fade()}
          timing={linearTiming({durationInFrames: transFrames})}
        />
      );
    }
  });

  return (
    <AbsoluteFill style={{backgroundColor: '#000'}}>
      <TransitionSeries>{series}</TransitionSeries>

      <Captions lines={props.lines} look={props.captions} />
      {props.hook ? <HookCard hook={props.hook} look={props.captions} /> : null}

      {props.voice ? <Audio src={staticFile(props.voice)} /> : null}
      {props.music ? <Audio loop src={staticFile(props.music)} volume={props.musicVolume} /> : null}
      {props.logo ? (
        <Sequence from={0}>
          <Audio src={staticFile(props.logo)} volume={props.logoVolume} />
        </Sequence>
      ) : null}
    </AbsoluteFill>
  );
};
