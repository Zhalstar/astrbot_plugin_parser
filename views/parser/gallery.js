import { setIcon } from "./icons.js";
import { action, makeElement, mediaUrl, t, translate } from "./ui.js";

const PREVIEW_COUNT = 9;
const STILL_DURATION = 3;

function renderGrid(entries, getItem, preview) {
  const grid = makeElement("div", "gallery-grid");
  grid.classList.toggle("gallery-single", entries.length === 1);
  grid.classList.toggle("gallery-pair", entries.length === 2);
  const tiles = entries.slice(0, PREVIEW_COUNT).map((index, position) => {
    const item = getItem(index);
    const tile = action("galleryPreview", item.kind === "video" ? "video-play" : "image", () => preview(position));
    tile.className = "gallery-tile";
    tile.toggleAttribute("data-moving", item.kind === "video");
    const image = makeElement("img");
    image.alt = "";
    image.hidden = true;
    image.addEventListener("error", () => { image.hidden = true; });
    tile.append(image);
    if (position === PREVIEW_COUNT - 1 && entries.length > PREVIEW_COUNT) {
      tile.append(makeElement("span", "gallery-more", `+${entries.length - PREVIEW_COUNT}`));
    }
    grid.append(tile);
    return { index, image };
  });
  return {
    grid,
    update() {
      for (const { index, image } of tiles) {
        const item = getItem(index);
        const url = mediaUrl(item.kind === "video" ? getItem(item.cover) : item);
        if (url && image.getAttribute("src") !== url) {
          image.src = url;
          image.hidden = false;
        }
      }
    },
  };
}

export function renderGallery(gallery, parent, getItem, openPreview, claimPlayback) {
  const { items: entries, soundtrack } = gallery;
  let pause;
  const preview = (position) => {
    pause?.();
    openPreview(entries, position);
  };
  const { grid, update: updateGrid } = renderGrid(entries, getItem, preview);
  parent.append(grid);
  if (!Number.isInteger(soundtrack)) return updateGrid;

  const player = makeElement("div", "gallery-player");
  const stage = makeElement("div", "gallery-stage");
  const placeholder = makeElement("span", "gallery-stage-placeholder");
  setIcon(placeholder, "image");
  placeholder.setAttribute("aria-hidden", "true");
  const image = makeElement("img");
  image.alt = "";
  image.hidden = true;
  image.addEventListener("error", () => { image.hidden = true; });
  const nextImage = new Image();
  const clip = makeElement("video");
  clip.muted = true;
  clip.playsInline = true;
  clip.preload = "metadata";
  clip.hidden = true;
  const audio = makeElement("audio");
  audio.preload = "metadata";
  audio.loop = true;
  const start = action("galleryPlay", "play", () => togglePlayback());
  start.classList.add("gallery-start");
  const controls = makeElement("div", "gallery-controls");
  controls.hidden = true;
  const toggle = action("galleryPlay", "play", () => togglePlayback());
  const progress = makeElement("input");
  progress.type = "range";
  progress.min = "0";
  progress.step = "0.01";
  progress.value = "0";
  progress.dataset.label = "galleryProgress";
  const inspect = action("galleryPreview", "image", () => preview(position));
  const status = makeElement("p", "status");
  status.setAttribute("role", "status");
  stage.append(placeholder, image, clip, start);
  controls.append(toggle, progress, inspect);
  player.append(stage, controls, status, audio);
  parent.prepend(player);

  const durations = entries.map((index) => {
    const item = getItem(index);
    return item.kind === "video" && item.duration > 0 ? item.duration : STILL_DURATION;
  });
  const starts = [];
  let total = 0;
  let time = 0;
  let position = 0;
  let frame;
  let playing = false;
  let started = false;
  let audioFailed = false;
  let cycleStart = 0;
  let lastAudioTime = 0;

  function updateTimeline() {
    total = 0;
    for (const [index, duration] of durations.entries()) {
      starts[index] = total;
      total += duration;
    }
    progress.max = String(total);
  }

  function showFrame(seeking = false) {
    while (position + 1 < entries.length && time >= starts[position + 1]) position++;
    while (position > 0 && time < starts[position]) position--;
    const item = getItem(entries[position]);
    const video = item.kind === "video";
    const poster = mediaUrl(video ? getItem(item.cover) : item);
    if (image.getAttribute("src") !== (poster || null)) {
      if (poster) image.src = poster;
      else image.removeAttribute("src");
      image.hidden = !poster;
    }
    image.alt = video ? "" : item.alt || t("image");
    const nextItem = getItem(entries[position + 1]);
    const nextPoster = mediaUrl(nextItem?.kind === "video" ? getItem(nextItem.cover) : nextItem);
    if (nextPoster && nextImage.getAttribute("src") !== nextPoster) nextImage.src = nextPoster;

    const url = video && started ? mediaUrl(item) : "";
    if (clip.getAttribute("src") !== (url || null)) {
      clip.pause();
      if (url) clip.src = url;
      else {
        clip.removeAttribute("src");
        clip.load();
      }
    }
    clip.hidden = !url || Boolean(clip.error) || clip.readyState < 2;
    image.classList.toggle("gallery-poster-covered", !clip.hidden);
    if (url && !clip.error && clip.readyState >= 1) {
      const elapsed = Math.max(0, time - starts[position]);
      const target = Math.min(elapsed, clip.duration);
      if (Number.isFinite(target) && (seeking || Math.abs(clip.currentTime - target) > 0.35)) {
        clip.currentTime = target;
      }
      if (playing && !audio.paused && !audio.seeking && audio.readyState >= 3 && !clip.ended && clip.paused) {
        clip.play().catch(() => {});
      }
    }
    progress.value = String(time);
  }

  function seekAudio() {
    const offset = Math.max(0, gallery.background_start) + time;
    const audioTime = offset % audio.duration;
    cycleStart = time - audioTime;
    lastAudioTime = audioTime;
    audio.currentTime = audioTime;
  }

  function setPlaying(value) {
    playing = value;
    toggle.dataset.label = value ? "galleryPause" : "galleryPlay";
    setIcon(toggle, value ? "pause" : "play");
    translate(controls);
  }

  pause = () => {
    cancelAnimationFrame(frame);
    audio.pause();
    clip.pause();
    setPlaying(false);
  };

  function syncTime() {
    if (!playing) return;
    if (!player.isConnected) {
      pause();
      return;
    }
    if (!audio.seeking) {
      const current = audio.currentTime;
      if (current < lastAudioTime - audio.duration / 2) cycleStart += audio.duration;
      lastAudioTime = current;
      time = Math.min(total, Math.max(0, cycleStart + current));
      showFrame();
      if (time >= total) pause();
    }
  }

  function tick() {
    syncTime();
    if (playing) frame = requestAnimationFrame(tick);
  }

  function togglePlayback() {
    if (playing) {
      pause();
      return;
    }
    if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
    claimPlayback(pause);
    if (time >= total) time = 0;
    started = true;
    start.hidden = true;
    controls.hidden = false;
    seekAudio();
    setPlaying(true);
    showFrame(true);
    audio.play().catch((error) => {
      if (error.name === "AbortError") return;
      audioFailed = true;
      update();
    });
    frame = requestAnimationFrame(tick);
  }

  function update() {
    const music = getItem(soundtrack);
    const url = mediaUrl(music);
    const ready = Number.isFinite(audio.duration) && audio.duration > 0;
    const unavailable = audioFailed || (audio.readyState >= 1 && !ready)
      || (!url && music?.preview_status !== "pending");
    grid.hidden = !unavailable;
    player.classList.toggle("gallery-player-unavailable", unavailable);
    stage.hidden = unavailable;
    controls.hidden = unavailable || !started;
    if (unavailable) {
      if (playing) pause();
      updateGrid();
    } else {
      if (url && audio.getAttribute("src") !== url) audio.src = url;
      showFrame();
    }
    start.disabled = !ready;
    status.hidden = !unavailable && ready;
    status.textContent = t(unavailable ? "galleryAudioUnavailable" : "loadingMedia");
  }

  audio.addEventListener("loadedmetadata", update);
  audio.addEventListener("timeupdate", syncTime);
  audio.addEventListener("error", () => {
    audioFailed = true;
    update();
  });
  audio.addEventListener("waiting", () => clip.pause());
  clip.addEventListener("loadedmetadata", () => {
    if (!getItem(entries[position]).duration && Number.isFinite(clip.duration) && clip.duration > 0) {
      durations[position] = clip.duration;
      updateTimeline();
    }
    showFrame(true);
  });
  for (const event of ["loadeddata", "error"]) clip.addEventListener(event, () => showFrame());
  progress.addEventListener("input", () => {
    time = Number(progress.value);
    clip.pause();
    seekAudio();
    showFrame(true);
    if (time >= total) pause();
  });

  updateTimeline();
  return update;
}
