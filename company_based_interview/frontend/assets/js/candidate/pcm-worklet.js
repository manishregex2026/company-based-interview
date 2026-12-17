// Runs on the audio thread: turns microphone samples into 16-bit PCM blocks.
class PcmCapture extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    const out = new Int16Array(channel.length);
    let peak = 0;
    for (let i = 0; i < channel.length; i++) {
      const s = Math.max(-1, Math.min(1, channel[i]));
      out[i] = s < 0 ? s * 32768 : s * 32767;
      peak = Math.max(peak, Math.abs(s));
    }
    this.port.postMessage({ pcm: out.buffer, peak }, [out.buffer]);
    return true;
  }
}
registerProcessor("pcm-capture", PcmCapture);
