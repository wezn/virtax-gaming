"""Video targets offered by the launcher, in megabits per second."""

from collections import deque
from itertools import pairwise


def tiers(economy, balanced, high, ultra):
    return {"economy": economy, "balanced": balanced, "high": high, "ultra": ultra}


# The desktop size is fixed at launch. The viewer can change the capture
# frequency and bitrate when reconnecting to that same desktop.
RATES = {
    900: {
        30: tiers(5, 10, 16, 24),
        60: tiers(8, 18, 26, 36),
        90: tiers(10, 22, 32, 44),
        120: tiers(12, 26, 38, 48),
    },
    1080: {
        30: tiers(6, 12, 20, 30),
        60: tiers(10, 18, 32, 45),
        90: tiers(14, 24, 42, 56),
        120: tiers(16, 30, 48, 64),
    },
    1440: {
        30: tiers(10, 20, 32, 44),
        60: tiers(16, 32, 52, 68),
    },
    2160: {30: tiers(20, 36, 52, 64)},
}

# Additional desktop capture rates are a separate offer. Never make them
# defaults on a fresh display or expose them to an old viewer or guest.
# Keep the peak below 100 Mbps. NVENC on GB10 rejects the 118 and
# 123 Mbps peaks at the decoder level we negotiate.
FAST_DESKTOP = {
    1440: {120: tiers(24, 48, 60, 72)},
    2160: {60: tiers(32, 56, 68, 80)},
}

# The VirGL monitor has a fixed scanout. Keep it separate from the display
# sizes that may be requested from a host desktop.
STREAMS = {
    **RATES,
    720: {
        30: tiers(3, 5, 8, 12),
        60: tiers(5, 8, 12, 18),
        90: tiers(7, 11, 16, 24),
        120: tiers(8, 14, 20, 28),
    },
}

# Last-resort video outputs for a link below the desktop's cheapest mode.
# Never resize the game's monitor, mouse coordinates or control surface.
SMALL = {1440: 10, 1080: 6, 900: 5, 720: 3, 540: 2, 360: 1}
AVC_HIGH = "h264-52"
AV1_DEEP = "av1-10"
AV1 = "av1", AV1_DEEP


def desktop_rates(height, codec, fast):
    """Only an opted-in AV1 connection gets these live presets and recovery targets."""
    modes = STREAMS[height]
    return modes | FAST_DESKTOP.get(height, {}) if fast == "1" and codec in AV1 else modes


def scaled_rate(height, fps):
    # At high refresh use the normal encoder budget for this size.
    # The smaller emergency rates are for 30 or 60 fps only.
    return STREAMS[height][fps]["economy"] if fps > 60 else SMALL[height]


def smaller_picture(height, delivered):
    if delivered is None:
        return None
    choices = [h for h, rate in SMALL.items() if h < height and rate <= delivered * 0.82]
    return max(choices, default=360 if height > 360 else None)


def options(query, height, default_fps, *, virtual=False, fast_desktop=False):
    """Never pass a client-supplied value to the encoder as an argument."""
    codec = query.get("codec")
    if codec not in ("h264", AV1_DEEP):
        codec = "av1"
    # Only the VM viewer explicitly probes High Profile level 5.2 before
    # requesting fast H.264. Keep the old 60 fps limit for other clients.
    if virtual and query.get("codec") == AVC_HIGH:
        codec = AVC_HIGH
    modes = STREAMS[height]
    if default_fps not in modes:
        default_fps = 60 if 60 in modes else 30
    # Both the authenticated gateway and private desktop validate the
    # selection. A legacy fps value alone never enables a faster mode.
    if fast_desktop and not virtual:
        modes = desktop_rates(height, query.get("codec"), query.get("fast"))
    fps = next((f for f in modes if str(f) == query.get("fps")), default_fps)
    if codec == "h264":
        fps = min(60, fps)
    quality = query.get("quality")
    if quality not in modes[fps]:
        quality = "balanced"
    selected = {"codec": codec, "fps": fps, "quality": quality}
    if fps not in STREAMS[height]:
        selected["fast"] = "1"
    return selected


def reduce_rate(height, fps, quality, delivered, *, rates=None):
    """Keep motion smooth if a smaller bitrate fits at the current frame rate."""
    if delivered is None:
        return None
    rates = rates or STREAMS[height]
    # Stay below the observed video delivery rate, allowing for bursts.
    # Audio has its own packets and is already excluded from the estimate.
    budget = min(delivered * 0.82, rates[fps][quality] * 0.85)
    choices = [
        (hz, bitrate, tier)
        for hz, modes in rates.items()
        for tier, bitrate in modes.items()
        if hz <= fps and bitrate < rates[fps][quality] and bitrate <= budget
    ]
    if choices:
        hz, _, tier = max(choices)
        return hz, tier
    minimum = min(rates)
    if rates[minimum]["economy"] < rates[fps][quality]:
        return minimum, "economy"
    return None


class Recovery:
    """Restore a stream only after repeated evidence of spare capacity.

    On a reduced stream, bracket an occasional real video frame with a
    one-byte marker. The browser times delivery on its own clock. No
    padding traffic or separate speed test competes with the game.
    """

    def __init__(self, height, fps, quality, *, rates=None):
        self.rates = rates or STREAMS[height]
        self.height = height
        self.target = fps, quality, None
        self.current = self.target
        self.lowering = False
        self.next_sample = float("inf")
        self.sample_id = self.choice = self.upgraded = None
        self.backoff = 0
        self.retry_at = self.sampled_at = 0
        self.low_rate = self.observed_low = None
        self.last_valid = 0
        self.recent = deque(maxlen=5)
        self.floors = deque(maxlen=4)
        self.pressure = None

    def change(self, fps, quality, scaled, now, *, up, delivered=None):
        if up:
            self.upgraded = now
        elif self.upgraded is not None and now - self.upgraded < 12:
            # A recently attempted step did not hold. Avoid bouncing
            # between two encoders when Wi-Fi or decoding is marginal.
            self.backoff = min(120, max(10, self.backoff * 2))
            self.upgraded = None
        else:
            self.backoff = 0
        self.current = fps, quality, scaled
        self.lowering = False
        self.choice = self.sample_id = None
        self.recent.clear()
        self.floors.clear()
        self.pressure = None
        # After dropping quality, let the slow link drain. A recently
        # failed upgrade still needs a cooldown, but we can watch for a
        # genuine change of link during that time.
        self.next_sample = now + (0.45 if up else 1.7)
        self.retry_at = self.next_sample + (0 if up else self.backoff)
        self.low_rate = self.observed_low = None
        if not up and self.backoff:
            if delivered:
                self.low_rate = delivered
            else:
                self.next_sample = self.retry_at
        if self.current == self.target:
            self.next_sample = float("inf")

    def sample(self, sequence, size, now):
        if self.choice or self.sample_id is not None or now < self.next_sample or size < 1024:
            return False
        self.sample_id = sequence
        self.sampled_at = now
        # Five separate frames span at least 0.9 s. On long-haul links
        # wait for each receipt before placing another delivery marker.
        self.next_sample = now + 0.225
        if now - self.last_valid > 3:
            self.recent.clear()
        return True

    def receipt(self, sequence, size, micros, backlog):
        if sequence != self.sample_id:
            return
        self.sample_id = None
        if self.choice:
            return
        # Coalesced messages have no useful timing. A slow draw, however,
        # is a reason to hold the lower setting, even on a fast link.
        if micros < 750:
            return
        self.last_valid = self.sampled_at
        # The relay holds a marked frame for 1 ms. Discount half of
        # that time but never infer a sub-millisecond transfer.
        rate = size * 8 / max(1000, micros - 500) if micros <= 200_000 and backlog < 0.035 else 0
        self.recent.append(rate)
        if len(self.recent) == self.recent.maxlen:
            # Require at least four of the five observations to fit, with
            # room for normal frame-size variation and sound.
            rates = sorted(self.recent)
            budget = rates[1] * 0.8
            if self.sampled_at < self.retry_at:
                # Only bypass backoff after seeing both a sustained low
                # rate and a large rise. A slow decoder on a fast link
                # alone should never cause an endless upgrade loop.
                if 0 < rates[3] <= 1.5 * self.low_rate:
                    self.observed_low = max(self.low_rate, rates[3])
                if not self.observed_low or budget < 2 * self.observed_low:
                    return
                self.backoff = self.retry_at = 0
            self.choice = self.improve(budget)

    def reduce(self, delivered):
        if not delivered:
            return None
        fps, quality, scaled = self.current
        lower = None
        if not scaled and STREAMS[self.height][30]["economy"] <= delivered * 0.9:
            lower = reduce_rate(self.height, fps, quality, delivered, rates=self.rates)
        if lower and lower[0] == fps:
            return *lower, None
        if fps > 60:
            # A 1440p desktop can keep 120 fps at full HD. Existing
            # 1080p streams still start their reductions at 900p.
            for height in (1080, 900, 720):
                if height < (scaled or self.height) and scaled_rate(height, fps) <= delivered * 0.82:
                    return fps, "economy", height
        floor = min(60, fps)
        if lower and lower[0] >= floor:
            return *lower, None
        # When stepping from 120 to 60 at the same reduced size we
        # can already cut the bitrate by more than half.
        if scaled and fps > 60 and SMALL[scaled] <= delivered * 0.82:
            return floor, "economy", scaled
        if smaller := smaller_picture(scaled or self.height, delivered):
            return floor, "economy", smaller
        return None

    def falling(self, draws, trips, idle):
        """See a clear drop in speed while the old video still trickles in.

        A pause in delivery is one long interval followed by a burst. Here
        almost every interval is long and the newest frame waited in a queue.
        Time when the sender itself held back does not count.
        """
        if self.choice or len(draws) < 24 or len(trips) < 24:
            return
        gaps = ((after - before, size) for (before, _), (after, size) in pairwise(list(draws)[-9:]))
        recent = [(gap - held, size) for (gap, size), held in zip(gaps, list(idle)[-8:], strict=True)]
        slow = [wait > 1.6 / self.current[0] for wait, _ in recent]
        if sum(slow) < 7:
            # At low rates eight frames can outlast the stall deadline.
            # For the largest streams accept two slow frames only if the
            # queue also grew by 70 ms. Otherwise require three or four.
            if (
                self.current[0] not in STREAMS[self.height]
                and not self.current[2]
                and min(wait for wait, _ in recent[-2:]) >= 0.045
                and trips[-1] - sorted(trips)[2] > 0.07
            ):
                recent = recent[-2:]
            elif min(wait for wait, _ in recent[-3:]) >= 0.03:
                recent = recent[-3:]
            elif all(slow[-4:]) and sum(wait for wait, _ in recent[-4:]) >= 0.09:
                recent = recent[-4:]
            else:
                return
        if trips[-1] - sorted(trips)[2] < 0.03:
            return
        # The change itself can delay one frame. It says little about the
        # speed that follows.
        steady = sorted(recent)[:-1]
        delivered = sum(size for _, size in steady) * 8e-6 / sum(wait for wait, _ in steady)
        if choice := self.reduce(delivered):
            self.choice = choice
            self.lowering = True

    def observe(self, sequence, draws, trips):
        # A link just below the encoder rate can alternate between
        # draining and refilling for seconds without a hard timeout.
        # Require two slow intervals and a queue on the recent path.
        # A stable long RTT or a single jump in latency is fine.
        if self.choice or sequence % 8 or len(draws) < 48 or len(trips) < 24:
            return
        delays = sorted(trips)
        first, middle, last = draws[-48][0], draws[-25][0], draws[-1][0]
        slow = min((middle - first) / 23, (last - middle) / 24) > 1.045 / self.current[0]
        # Near saturation, frame rate can look healthy while every
        # picture is a little later. Compare non-overlapping windows
        # so a one-time route change cannot look like a growing queue.
        rising = False
        if sequence % 24 == 0:
            # A route can add delay separately in each direction. Don't
            # combine pressure seen on the old path with a new baseline.
            if self.floors and delays[2] - self.floors[-1] > 0.024:
                self.pressure = None
            self.floors.append(delays[2])
            if len(self.floors) == 4:
                a, b, c, d = self.floors
                # A queue grows across all three intervals. A step in
                # latency followed by ordinary jitter can look similar
                # when a busy renderer already delivers below target.
                steps = b - a, c - b, d - c
                rising = d - a > 0.024 and min(steps) > max(0.004, max(steps) / 3)
        if not rising:
            if not slow or delays[12] - delays[2] <= 0.014:
                return
            # An abrupt RTT increase can delay two groups of draws
            # while the sender refills the link. Confirm on a second
            # set of receipts with none of the old route remaining.
            if self.pressure is None or sequence - self.pressure > 48:
                self.pressure = sequence
            if sequence - self.pressure < 24:
                return
        delivered = sum(n for _, n in list(draws)[-47:]) * 8e-6 / (last - first)
        if choice := self.reduce(delivered):
            self.choice = choice
            self.lowering = True

    def improve(self, budget):
        rates = self.rates
        fps, quality, scaled = self.current
        goal, tier, _ = self.target
        if budget >= rates[goal][tier]:
            return self.target
        current = scaled_rate(scaled, fps) if scaled else rates[fps][quality]
        choices = [
            (hz, rate, name, None)
            for hz, modes in rates.items()
            if fps <= hz <= goal
            for name, rate in modes.items()
            if current * 1.25 <= rate <= min(budget, modes[tier])
        ]
        if goal > 60:
            for height in (1080, 900, 720):
                if height < self.height and current * 1.25 <= (rate := scaled_rate(height, goal)) <= budget:
                    choices.append((goal, rate, "economy", height))
        if choices:
            hz, _, name, out = max(choices)
            return hz, name, out
        if scaled and fps <= 60:
            for height, rate in SMALL.items():
                if scaled < height < self.height and rate <= budget:
                    return fps, quality, height
        return None
