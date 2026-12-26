// The short tones of a call: who comes and goes, the microphone turned off
// and on.

(function () {
  // Quiet: a nicety, not an alert.
  const VOLUME = 0.08;

  // In hertz and seconds. What begins rises, what ends falls; someone else is
  // a single tone.
  const CUES = {
    join: [{ frequency: 440, length: 0.1 }, { frequency: 660, length: 0.12 }],
    leave: [{ frequency: 660, length: 0.1 }, { frequency: 440, length: 0.12 }],
    peerJoin: [{ frequency: 620, length: 0.09 }],
    peerLeave: [{ frequency: 380, length: 0.09 }],
    mute: [{ frequency: 300, length: 0.06 }],
    unmute: [{ frequency: 500, length: 0.06 }],
  };

  window.playCallCue = function playCallCue(context, name) {
    let at = context.currentTime;
    for (const { frequency, length } of CUES[name]) {
      const tone = context.createOscillator();
      const volume = context.createGain();
      tone.frequency.value = frequency;
      // Up and down again within the tone: one that is cut clicks.
      volume.gain.setValueAtTime(0, at);
      volume.gain.linearRampToValueAtTime(VOLUME, at + 0.005);
      volume.gain.linearRampToValueAtTime(0, at + length);
      tone.connect(volume).connect(context.destination);
      tone.start(at);
      tone.stop(at + length);
      at += length;
    }
  };
})();
