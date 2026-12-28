// Runs on the audio thread: batches the (already 16 kHz, mono) samples into
// 32 ms chunks of 16-bit PCM and hands them to the offscreen page.
class Capture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.buffer = new Int16Array(512);
    this.quiet = options?.processorOptions?.precise ? new Float32Array(512) : null;
    this.peak = 0;
    this.length = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input.length) return true;
    const channels = input.length;
    const frames = input[0].length;
    // Match the player's near-cancellation guard on the analysis copy.
    let mix=channels;
    if (channels===2 && frames>=64) {
      let power=0, sumPower=0;
      for (let i=0; i<frames; i++) {
        const l=input[0][i], r=input[1][i], sum=l+r;
        power+=l*l+r*r;
        sumPower+=sum*sum;
      }
      if (power && sumPower<=.01*power) mix=1;
    }
    for (let i = 0; i < frames; i++) {
      let sum = 0;
      for (let c = 0; c < mix; c++) sum += input[c][i];
      const v = Math.max(-1, Math.min(1, sum / mix));
      if (this.quiet) {
        this.quiet[this.length] = v;
        this.peak = Math.max(this.peak, Math.abs(v));
      }
      this.buffer[this.length++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      if (this.length === this.buffer.length) {
        let packet = this.buffer.buffer;
        if (this.quiet && this.peak > 0 && this.peak < .03125) {
          const shift = Math.min(8, Math.floor(Math.log2(.98 / this.peak)));
          const scale = 32768 * (1 << shift);
          packet = new ArrayBuffer(1025);
          const words = new Int16Array(packet, 0, 512);
          for (let j = 0; j < words.length; j++) words[j] = Math.round(this.quiet[j] * scale);
          new Uint8Array(packet)[1024] = shift;
        }
        this.peak = 0;
        this.port.postMessage(packet, [packet]);
        this.buffer = new Int16Array(512);
        this.length = 0;
      }
    }
    return true;
  }
}

registerProcessor("rtsubs-capture", Capture);
