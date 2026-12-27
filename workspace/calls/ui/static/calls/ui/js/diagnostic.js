// The connection test: the microphone, the network, then a call this page
// makes to itself, whose signals go through the server like those of any call.
//
// The dialog it runs in opens on the window event `call-diagnostic`.

(function () {
  const GATHERING_MS = 5000;
  const CALL_MS = 25000;
  const METER_MS = 50;
  // What audioLevelOf() tells of a voice that fills the bar.
  const FULL = 0.25;

  // The types of the ICE candidates the browser finds: how far it reaches.
  async function candidateTypes(iceServers) {
    const types = new Set();
    const connection = new RTCPeerConnection({ iceServers });
    const gathered = new Promise((resolve) => {
      connection.onicecandidate = ({ candidate }) => {
        if (candidate) types.add(candidate.type);
        else resolve();
      };
      setTimeout(resolve, GATHERING_MS);
    });
    connection.createDataChannel('');
    await connection.setLocalDescription(await connection.createOffer());
    await gathered;
    connection.close();
    return types;
  }

  window.callDiagnostic = function callDiagnostic() {
    // Aborted, a run lets go of what it holds and reports nothing more.
    let run = new AbortController();
    // Hands a signal the server sent back to the end of the test call it is
    // for.
    let route = () => {};

    return {
      steps: [
        { key: 'microphone', label: gettext('Microphone access'), status: 'pending', detail: '' },
        { key: 'network', label: gettext('Network / ICE servers'), status: 'pending', detail: '' },
        { key: 'call', label: gettext('Server relay + WebRTC loopback'), status: 'pending', detail: '' },
      ],
      running: false,
      summary: '',
      // Percents of the bar, null until the page hears itself.
      level: null,
      hearing: false,

      open() {
        this.$root.showModal();
        this.start();
      },

      onEcho(detail) {
        route(detail);
      },

      stop() {
        run.abort();
        for (const step of this.steps) Object.assign(step, { status: 'pending', detail: '' });
        Object.assign(this, { running: false, summary: '', hearing: false });
      },

      async start() {
        this.stop();
        run = new AbortController();
        const { signal } = run;
        const report = (key, status, detail) => {
          if (signal.aborted) return;
          Object.assign(this.steps.find((step) => step.key === key), { status, detail });
        };
        this.running = true;

        const microphone = await this._testMicrophone(signal, report);
        const iceServers = (await callsApi.read('/ice-servers')) ?? [];
        if (signal.aborted) return;
        const accepted = await this._testNetwork(iceServers, report);
        if (signal.aborted) return;
        const connected = accepted && await this._testCall({ iceServers, microphone, signal, report });
        if (signal.aborted) return;

        this.running = false;
        if (!connected) {
          this.summary = gettext('Connection problem detected. Calls may not work here.');
          // Nothing is left to listen to.
          run.abort();
        } else if (this.steps.every(({ status }) => status === 'pass')) {
          this.summary = gettext('Everything works. Your connection is ready for calls.');
        } else {
          this.summary = gettext('Calls should work, but some checks need attention.');
        }
      },

      // The rest of the test runs without a microphone too.
      async _testMicrophone(signal, report) {
        report('microphone', 'running', gettext('Requesting microphone...'));
        let microphone;
        try {
          microphone = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch {
          report('microphone', 'fail', gettext('Microphone unavailable or permission denied.'));
          return new MediaStream();
        }
        const release = () => microphone.getTracks().forEach((track) => track.stop());
        if (signal.aborted) release();
        else signal.addEventListener('abort', release);
        report('microphone', 'pass', gettext('Microphone captured.'));
        return microphone;
      },

      // Whether the browser takes the servers: it opens no connection at all
      // with an address it cannot read, or a TURN server without credentials.
      async _testNetwork(iceServers, report) {
        report('network', 'running', gettext('Gathering ICE candidates...'));
        let types;
        try {
          types = await candidateTypes(iceServers);
        } catch {
          report('network', 'fail', gettext('ICE servers refused by the browser.'));
          return false;
        }
        if (types.has('relay')) report('network', 'pass', gettext('TURN reachable.'));
        else if (types.has('srflx')) report('network', 'pass', gettext('STUN reachable (no TURN).'));
        else if (types.has('host')) report('network', 'warn', gettext('Local network only.'));
        else report('network', 'fail', gettext('No candidates gathered.'));
        return true;
      },

      // Whether the two ends reached each other.
      _testCall({ iceServers, microphone, signal, report }) {
        report('call', 'running', gettext('Connecting through the server...'));
        const runId = newUuid();
        let echoed = false;
        return new Promise((resolve) => {
          const finish = (connected, detail) => {
            clearTimeout(timer);
            report('call', connected ? 'pass' : 'fail', detail);
            resolve(connected);
          };
          const timer = setTimeout(() => finish(false, echoed
            ? gettext('Server relay OK, but the media connection timed out (NAT/firewall?).')
            : gettext('No response from the server relay.')), CALL_MS);

          // `lane` is where the signals of an end are headed.
          const end = (lane, onStream) => new CallMesh({
            iceServers,
            microphone,
            onStream,
            send: (_uuid, payload) => callsApi.send('/diagnostic-signal', {
              body: { lane, signal: payload, run_id: runId },
            }),
            onConnected: () => finish(true, gettext('Connected end-to-end through the server.')),
          });
          const caller = end('to_callee', () => {});
          const callee = end('to_caller', (_uuid, stream) => this._hear(stream, signal));
          route = ({ run_id: echoedRun, lane, signal: payload }) => {
            if (echoedRun !== runId) return;
            if (!echoed) report('call', 'running', gettext('Server relay OK. Establishing media...'));
            echoed = true;
            if (lane === 'to_callee') callee.receive('caller', payload);
            else caller.receive('callee', payload);
          };
          signal.addEventListener('abort', () => {
            route = () => {};
            caller.close();
            callee.close();
            finish(false);
          });
          callee.connect('caller', false);
          caller.connect('callee', true);
        });
      },

      // What came back through the test call: a bar that moves with the voice,
      // and the voice itself for who asks to hear it.
      _hear(stream, signal) {
        if (this.level !== null || !stream.getAudioTracks().length) return;
        this.$refs.monitor.srcObject = stream;
        const audio = new AudioContext();
        const level = audioLevelOf(audio, stream);
        const timer = setInterval(() => {
          this.level = Math.min(100, Math.round((level() / FULL) * 100));
        }, METER_MS);
        this.level = 0;
        signal.addEventListener('abort', () => {
          clearInterval(timer);
          audio.close();
          this.level = null;
          this.$refs.monitor.srcObject = null;
        });
      },
    };
  };
})();
