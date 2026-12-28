'use strict';

// Stand-ins for the media API of a browser: they connect nothing, and note
// what they are asked.

class FakeTrack {
  constructor(kind) {
    this.kind = kind;
    this.enabled = true;
    this.stopped = false;
  }

  stop() {
    this.stopped = true;
  }
}

class FakeStream {
  constructor(tracks = []) {
    this.tracks = [...tracks];
  }

  addTrack(track) {
    this.tracks.push(track);
  }

  getTracks() {
    return this.tracks;
  }

  getAudioTracks() {
    return this.tracks.filter(({ kind }) => kind === 'audio');
  }

  getVideoTracks() {
    return this.tracks.filter(({ kind }) => kind === 'video');
  }
}

function lane(kind, track = null) {
  const sender = { track, replaceTrack: async (next) => { sender.track = next; } };
  return { sender, receiver: { track: { kind } }, direction: 'recvonly' };
}

// One end of a connection. `opened` holds every one a test opened, in order.
class FakeConnection {
  static opened = [];

  constructor(options) {
    this.options = options;
    this.lanes = [];
    this.candidates = [];
    this.offers = 0;
    this.restarts = 0;
    this.closed = false;
    this.localDescription = null;
    this.remoteDescription = null;
    this.iceConnectionState = 'new';
    FakeConnection.opened.push(this);
  }

  addTrack(track) {
    this.lanes.push(lane(track.kind, track));
  }

  addTransceiver(trackOrKind) {
    const track = typeof trackOrKind === 'string' ? null : trackOrKind;
    const added = lane('video', track);
    this.lanes.push(added);
    return added;
  }

  getTransceivers() {
    return this.lanes;
  }

  async createOffer() {
    this.offers += 1;
    return { type: 'offer', sdp: `offer ${this.offers}` };
  }

  async createAnswer() {
    return { type: 'answer', sdp: `answer to ${this.remoteDescription.sdp}` };
  }

  async setLocalDescription(description) {
    this.localDescription = description;
  }

  // An offer opens the lanes it carries at the end that takes it.
  async setRemoteDescription(description) {
    if (description.type === 'offer' && !this.remoteDescription) this.lanes.push(lane('video'));
    this.remoteDescription = description;
  }

  async addIceCandidate(candidate) {
    this.candidates.push(candidate);
  }

  restartIce() {
    this.restarts += 1;
  }

  close() {
    this.closed = true;
  }

  // What the browser does by itself.
  reach(state) {
    this.iceConnectionState = state;
    this.oniceconnectionstatechange();
  }

  shows() {
    return this.lanes.find(({ receiver }) => receiver.track.kind === 'video')?.sender.track ?? null;
  }
}

// Lets everything that was waiting for an answer run.
const settled = () => new Promise(setImmediate);

module.exports = { FakeConnection, FakeStream, FakeTrack, settled };
