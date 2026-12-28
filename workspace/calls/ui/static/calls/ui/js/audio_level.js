// Returns the function that reads how loud `stream` is at the moment, from 0
// to 1. The stream holds an audio track.
window.audioLevelOf = function audioLevelOf(context, stream) {
  const analyser = context.createAnalyser();
  analyser.fftSize = 512;
  context.createMediaStreamSource(stream).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  return function level() {
    analyser.getFloatTimeDomainData(samples);
    return Math.hypot(...samples) / Math.sqrt(samples.length);
  };
};
