"""
Synthetic end-to-end test of the solver: a cone-shaped tree, a phone walked
around it, noisy decodes with some wrong IDs. Run with:

    python calibration/test_sfm.py
"""

import time

import numpy as np

from sfm import Reconstruction, STATUS_GOOD


def make_tree(n, rng, height=1.8, base_radius=0.65, turns=14):
    t = np.linspace(0, 1, n)
    z = height * t + rng.normal(0, 0.015, n)
    depth = rng.uniform(0.45, 1.0, n)          # how far out on the branch
    r = base_radius * (1 - z / (height * 1.08)) * depth
    theta = 2 * np.pi * turns * t + rng.normal(0, 0.15, n)
    return np.column_stack([r * np.cos(theta), r * np.sin(theta), z]), depth


def look_at(C, target, roll=0.0):
    f = target - C
    f /= np.linalg.norm(f)
    right = np.cross(f, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    down = np.cross(f, right)
    R = np.vstack([right, down, f])
    c, s = np.cos(roll), np.sin(roll)
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]) @ R
    return R, -R @ C


def simulate_views(P, depth, rng, nviews=18, size=(540, 960), f=780.0,
                   noise=0.8, wrong_id_rate=0.02, with_gravity=True, sweep=330):
    w, h = size
    n = len(P)
    views = []
    start = rng.uniform(0, 360)
    for k in range(nviews):
        phi = np.radians(start + sweep * k / max(nviews - 1, 1) + rng.normal(0, 4))
        dist = rng.uniform(2.0, 2.7)
        C = np.array([dist * np.cos(phi), dist * np.sin(phi), rng.uniform(0.9, 1.5)])
        target = np.array([0, 0, 0.9]) + rng.normal(0, 0.05, 3)
        R, t = look_at(C, target, roll=rng.normal(0, 0.05))

        Xc = P @ R.T + t
        uv = np.column_stack([f * Xc[:, 0] / Xc[:, 2] + w / 2, f * Xc[:, 1] / Xc[:, 2] + h / 2])
        uv += rng.normal(0, noise, uv.shape)

        # occlusion: LEDs on the far side or deep in the branches are hidden
        radial = P[:, :2] / (np.linalg.norm(P[:, :2], axis=1, keepdims=True) + 1e-9)
        to_cam = C[:2] / np.linalg.norm(C[:2])
        facing = radial @ to_cam
        p_vis = np.clip((facing + 0.35) / 0.6, 0, 1) * (0.55 + 0.45 * depth)
        vis = (rng.uniform(size=n) < p_vis) & (uv[:, 0] > 0) & (uv[:, 0] < w) \
            & (uv[:, 1] > 0) & (uv[:, 1] < h)

        obs = []
        for i in np.nonzero(vis)[0]:
            led = int(i)
            if rng.uniform() < wrong_id_rate:
                led = int(rng.integers(n))
            obs.append((led, uv[i, 0], uv[i, 1]))

        up = None
        if with_gravity:
            up = R @ np.array([0, 0, 1.0]) + rng.normal(0, 0.01, 3)
            up /= np.linalg.norm(up)
        views.append((obs, size, up))
    return views


def similarity_align(A, B):
    """Umeyama: find s, R, t minimising |s R A + t - B|."""
    ma, mb = A.mean(0), B.mean(0)
    A0, B0 = A - ma, B - mb
    U, S, Vt = np.linalg.svd(B0.T @ A0 / len(A))
    D = np.eye(3)
    if np.linalg.det(U @ Vt) < 0:
        D[2, 2] = -1
    R = U @ D @ Vt
    s = np.trace(np.diag(S) @ D) / A0.var(0).sum()
    return s, R, mb - s * R @ ma


def run(seed, nled=499, with_gravity=True, verbose=True):
    rng = np.random.default_rng(seed)
    P, depth = make_tree(nled, rng)
    views = simulate_views(P, depth, rng, with_gravity=with_gravity)

    rec = Reconstruction(nled)
    t0 = time.time()
    for k, (obs, size, up) in enumerate(views):
        s = rec.add_view(obs, size, up)
        if verbose:
            print('view {:2d}: {:3d} obs  {:<55s} counts={} f={} rms={} ({:.2f}s)'.format(
                k, s.get('n_obs', 0), s['reason'], s['counts'], s['focal'], s['rms_px'],
                s.get('seconds', 0)))
    elapsed = time.time() - t0

    out = rec.export()
    world = np.array(out['world'])
    known = [i for i in range(nled) if i not in set(out['missing'])]
    s, R, t = similarity_align(world[known], P[known])
    aligned = (s * world[known] @ R.T) + t
    err = np.linalg.norm(aligned - P[known], axis=1)
    height = P[:, 2].max() - P[:, 2].min()

    # up axis: the reconstructed z should map onto the true z
    up_err = np.degrees(np.arccos(np.clip((R @ [0, 0, 1.0])[2], -1, 1)))

    status = rec.status()
    result = {
        'seed': seed,
        'gravity': with_gravity,
        'missing': len(out['missing']),
        'good': int((status == STATUS_GOOD).sum()),
        'median_err_pct': 100 * np.median(err) / height,
        'p95_err_pct': 100 * np.percentile(err, 95) / height,
        'up_err_deg': up_err,
        'focal': rec.f,
        'seconds': elapsed,
    }
    print('seed {seed} gravity={gravity}: missing={missing} good={good} '
          'median err={median_err_pct:.2f}% p95={p95_err_pct:.2f}% of height, '
          'up err={up_err_deg:.1f} deg, f={focal:.0f} (true 780), {seconds:.1f}s'.format(**result))
    return result


if __name__ == '__main__':
    results = [run(0, verbose=True)]
    results += [run(seed, verbose=False) for seed in (1, 2)]
    results += [run(3, with_gravity=False, verbose=False)]
    for r in results:
        assert r['missing'] < 25, r
        assert r['median_err_pct'] < 1.0, r
        assert r['p95_err_pct'] < 3.0, r
        assert r['up_err_deg'] < 5.0, r
    print('OK')
