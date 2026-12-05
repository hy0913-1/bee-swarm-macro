"""Flower-height estimates and local patch scores. No process or input access."""
import math

from bss_gathering import contains, flat_distance


def bloom_samples(parts, previous_top=None):
    """Estimate visible growth from tile height; preserve the full-height mark."""
    if len(parts) < 16:
        return None, previous_top
    heights = sorted(p['position'][1] for p in parts)
    top = heights[int((len(heights)-1)*.98)]
    if previous_top is not None:top = max(top,previous_top)
    samples = [{'position':p['position'],
                'bloom':min(1,max(0,1-(top-p['position'][1])/p['size'][1]))}
               for p in parts]
    return samples, top


class FlowerMap:
    def __init__(self, samples):
        self.samples = samples
        self.bins = {}
        self.scores = {}
        for sample in samples:
            p = sample['position']
            self.bins.setdefault((math.floor(p[0]/8), math.floor(p[2]/8)), []).append(sample)

    def density(self, position):
        # A tool-sized patch, including empty space. An isolated tall flower
        # must not score like an entire patch of tall flowers.
        key = (round(position[0], 1), round(position[2], 1))
        if key in self.scores:
            return self.scores[key]
        bx, bz = math.floor(position[0]/8), math.floor(position[2]/8)
        score = 0
        for x in range(bx-1, bx+2):
            for z in range(bz-1, bz+2):
                for sample in self.bins.get((x,z), ()):
                    distance = flat_distance(position, sample['position'])
                    if distance < 8:
                        score += (1-distance/8)*sample['bloom']
        # Flowers occupy a four-stud grid; radial linear weights integrate
        # to pi*r^2/3. This is a visual abundance proxy, not a pollen count.
        result = min(1, max(0, score/(math.pi*64/48)))
        self.scores[key] = result
        return result

    def best_patch(self, field, position, margin, recent=(), reachable=None):
        candidates = []
        for cell in sorted(self.bins):
            sample = self.bins[cell][0]
            p = (sample['position'][0], field['position'][1]+3, sample['position'][2])
            if not contains(field, p, margin) or flat_distance(position,p) < 4:
                continue
            if any(flat_distance(p, visited) < 6 for visited in recent):
                continue
            if reachable is not None and not reachable(p):continue
            candidates.append((p, self.density(p), flat_distance(position,p)))
        nearby = [c for c in candidates if c[2] <= 32 and c[1] >= .45]
        choices = nearby or candidates
        if not choices:
            return None
        p, density, _ = max(choices, key=lambda c:(c[1]-.006*c[2], -c[2], c[0]))
        return p, density
