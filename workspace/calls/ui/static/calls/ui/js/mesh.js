// The WebRTC connections of a page to everyone else in its call, one each.
//
// Of the two ends of a connection one leads: it makes the offer, and another
// one for as long as they are not connected. The other end only answers, so
// two offers never cross and nobody has to decide which of them gives way.

(function () {
  // How long an offer has to connect the two ends before it is made again:
  // it may have been lost, or its answer.
  const OFFER_MS = 15000;
  // A connection that drops mostly comes back by itself.
  const DROP_MS = 3000;
  // In a row. After that, the network lets nothing through between the two.
  const MAX_OFFERS = 5;

  // A negotiation that fails costs one connection, not the call.
  function warn(error) {
    console.warn('Call negotiation failed:', error);
  }

  class CallMesh {
    // `send(uuid, signal)` carries a signal to receive(), in the page of that
    // participant. `onStream(uuid, stream)` hands over what comes in from
    // them, once per track it gains, and `onConnected(uuid)` says that they
    // are reached.
    constructor({ iceServers, microphone, send, onStream, onConnected = () => {} }) {
      this._iceServers = iceServers;
      this._microphone = microphone;
      this._send = send;
      this._onStream = onStream;
      this._onConnected = onConnected;
      this._video = null;
      this._peers = new Map();
    }

    connect(uuid, leads) {
      const connection = new RTCPeerConnection({ iceServers: this._iceServers });
      const peer = { connection, leads, video: null, early: [], offers: 0, timer: null };
      this._peers.set(uuid, peer);

      const incoming = new MediaStream();
      connection.ontrack = ({ track }) => {
        incoming.addTrack(track);
        this._onStream(uuid, incoming);
      };
      connection.onicecandidate = ({ candidate }) => {
        if (candidate) this._send(uuid, { candidate });
      };
      connection.oniceconnectionstatechange = () => this._watch(uuid, peer);

      for (const track of this._microphone.getTracks()) connection.addTrack(track, this._microphone);
      if (leads) {
        // Opened whether or not there is something to show: a video is then
        // shown, changed and hidden without negotiating again.
        peer.video = connection.addTransceiver(this._video ?? 'video').sender;
        this._offer(uuid, peer).catch(warn);
      }
    }

    // Takes in what the page of `uuid` sent.
    receive(uuid, signal) {
      const peer = this._peers.get(uuid);
      return peer ? this._take(uuid, peer, signal).catch(warn) : Promise.resolve();
    }

    // Shows a video track to everyone, whoever comes in later included. Null
    // hides it.
    showVideo(track) {
      this._video = track;
      for (const { video } of this._peers.values()) video?.replaceTrack(track);
    }

    disconnect(uuid) {
      const peer = this._peers.get(uuid);
      if (!peer) return;
      clearTimeout(peer.timer);
      peer.connection.close();
      this._peers.delete(uuid);
    }

    close() {
      for (const uuid of this._peers.keys()) this.disconnect(uuid);
    }

    async _offer(uuid, peer) {
      peer.offers += 1;
      this._offerAgain(uuid, peer, OFFER_MS);
      const { connection } = peer;
      await connection.setLocalDescription(await connection.createOffer());
      this._send(uuid, { description: connection.localDescription });
    }

    _offerAgain(uuid, peer, delay) {
      clearTimeout(peer.timer);
      if (!peer.leads || peer.offers === MAX_OFFERS) return;
      peer.timer = setTimeout(() => {
        peer.connection.restartIce();
        this._offer(uuid, peer).catch(warn);
      }, delay);
    }

    async _take(uuid, peer, { description, candidate }) {
      const { connection } = peer;
      if (candidate) {
        // Each signal is a request of its own: a candidate may overtake the
        // description it goes with.
        if (connection.remoteDescription) await connection.addIceCandidate(candidate);
        else peer.early.push(candidate);
        return;
      }
      await connection.setRemoteDescription(description);
      if (description.type === 'offer') {
        // The lane the offer opened. One added by this end would be another
        // lane, which the leading end never hears of.
        const lane = connection.getTransceivers().find(({ receiver }) => receiver.track.kind === 'video');
        lane.direction = 'sendrecv';
        peer.video = lane.sender;
        await peer.video.replaceTrack(this._video);
        await connection.setLocalDescription(await connection.createAnswer());
        this._send(uuid, { description: connection.localDescription });
      }
      for (const early of peer.early.splice(0)) await connection.addIceCandidate(early);
    }

    _watch(uuid, peer) {
      const state = peer.connection.iceConnectionState;
      if (state === 'connected' || state === 'completed') {
        clearTimeout(peer.timer);
        peer.offers = 0;
        this._onConnected(uuid);
      } else if (state === 'disconnected' || state === 'failed') {
        this._offerAgain(uuid, peer, DROP_MS);
      }
    }
  }

  window.CallMesh = CallMesh;
})();
