"""
Incremental 3D reconstruction of LED positions from decoded camera views.

Each view is a set of (led_index, x, y) image observations captured at one
instant. Because every observation carries its LED index, matching points
across views needs no feature matching. Reconstruction is then:

  1. Initialise from the best pair of views (essential matrix).
  2. Register each new view against the known LEDs (PnP + RANSAC).
  3. Triangulate LEDs seen by 2+ registered views.
  4. Bundle-adjust every camera pose, every LED and the focal length together,
     then drop observations that don't fit.

Scale is arbitrary; export() aligns the result (up = gravity or the
cameras' average up direction) and normalises it to fit -1..1 with z up,
the format scripts expect.
"""

import time

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.sparse import coo_matrix

STATUS_UNSEEN = 0   # never decoded in any view
STATUS_SEEN = 1     # decoded, but not triangulated yet
STATUS_WEAK = 2     # triangulated, but few views or a narrow viewing angle
STATUS_GOOD = 3     # triangulated from 3+ views spread over a wide angle

MIN_VIEW_OBS = 6      # close-ups may only decode a handful of lights
MIN_INIT_COMMON = 20
MIN_PNP_POINTS = 6    # placed lights needed in a view to locate the camera
GOOD_MIN_VIEWS = 3
GOOD_MIN_ANGLE = 25.0   # degrees
MIN_TRI_ANGLE = 3.0     # degrees


def rotate(points, rvecs):
    """Rotate points by axis-angle vectors (row-wise)."""
    theta = np.linalg.norm(rvecs, axis=1)[:, np.newaxis]
    with np.errstate(invalid='ignore', divide='ignore'):
        v = np.nan_to_num(rvecs / theta)
    dot = np.sum(points * v, axis=1)[:, np.newaxis]
    cos_t = np.cos(theta)
    sin_t = np.sin(theta)
    return cos_t * points + sin_t * np.cross(v, points) + dot * (1 - cos_t) * v


class View:

    def __init__(self, vid, obs, size, up=None):
        self.id = vid
        self.obs = obs              # {led: np.array([x, y])}
        self.size = tuple(size)     # (w, h)
        self.up = None if up is None else np.asarray(up, float)
        self.rvec = None
        self.tvec = None
        self.outliers = set()

    @property
    def registered(self):
        return self.rvec is not None

    def R(self):
        return cv2.Rodrigues(self.rvec)[0]

    def center(self):
        return -self.R().T @ self.tvec

    def inlier_leds(self):
        return [l for l in self.obs if l not in self.outliers]

    def to_dict(self):
        return {
            'id': self.id,
            'size': list(self.size),
            'up': None if self.up is None else self.up.tolist(),
            'obs': [[int(l), float(p[0]), float(p[1])] for l, p in self.obs.items()],
        }


class Reconstruction:

    def __init__(self, nled, focal=None):
        self.nled = nled
        self.views = []
        self.points = {}            # {led: np.array([x, y, z])}
        self.size = None
        self.f = focal
        self._next_id = 0

    # ------------------------------------------------------------------ api

    @property
    def initialized(self):
        return bool(self.points)

    def K(self):
        w, h = self.size
        return np.array([[self.f, 0, w / 2.0],
                         [0, self.f, h / 2.0],
                         [0, 0, 1]], dtype=float)

    def add_view(self, obs, size, up=None, optimize=True):
        """
        obs: iterable of (led, x, y) in pixels of an image of `size` (w, h).
        up:  optional gravity 'up' unit vector in camera coordinates
             (x right, y down, z forward).
        Returns a summary dict describing what happened to the view.
        """
        t_start = time.time()
        size = (int(size[0]), int(size[1]))
        if self.size is None:
            self.size = size
            if self.f is None:
                # typical phone main camera: ~65-70 deg across the long side
                self.f = 0.75 * max(size)
        elif size != self.size:
            return self._summary(None, False, 'size_changed', 'image size changed '
                                 '(keep the same phone orientation)')

        clean = {}
        dupes = set()
        for led, x, y in obs:
            led = int(led)
            if not 0 <= led < self.nled:
                continue
            if led in clean:
                dupes.add(led)
            clean[led] = np.array([float(x), float(y)])
        for led in dupes:
            del clean[led]

        if len(clean) < MIN_VIEW_OBS:
            return self._summary(None, False, 'too_few', 'too few LEDs decoded ({})'.format(len(clean)))

        view = View(self._next_id, clean, size, up)
        view.n_known = sum(1 for l in clean if l in self.points)
        self._next_id += 1
        self.views.append(view)

        if not self.initialized:
            if self._try_initialize(optimize):
                code, reason = 'initialized', 'initialized from 2 viewpoints'
            else:
                code, reason = 'waiting', 'waiting for a second viewpoint (step 20-40 degrees around the tree)'
        else:
            if self._register(view):
                code, reason = 'registered', 'registered'
            elif view.n_known < MIN_PNP_POINTS:
                code, reason = 'few_known', 'could not place this view (too few known LEDs in sight)'
            else:
                code, reason = 'inconsistent', "could not place this view (known LEDs don't agree)"
            if optimize:
                self._refresh()

        summary = self._summary(view, view.registered, code, reason)
        summary['seconds'] = round(time.time() - t_start, 3)
        return summary

    def optimize(self):
        if not self.initialized:
            self._try_initialize(True)
        else:
            self._refresh()

    def status(self):
        s = np.zeros(self.nled, dtype=np.int8)
        for v in self.views:
            for led in v.obs:
                s[led] = STATUS_SEEN
        for led in self.points:
            nviews, angle = self._point_quality(led)
            s[led] = STATUS_GOOD if (nviews >= GOOD_MIN_VIEWS and angle >= GOOD_MIN_ANGLE) \
                else STATUS_WEAK
        return s

    def stats(self):
        s = self.status()
        rms = self._rms()
        return {
            'views_total': len(self.views),
            'views_registered': sum(v.registered for v in self.views),
            'counts': [int((s == k).sum()) for k in range(4)],
            'focal': None if self.f is None else round(float(self.f), 1),
            'rms_px': None if rms is None else round(rms, 2),
        }

    # ------------------------------------------------------------ internals

    def _summary(self, view, accepted, code, reason):
        out = {'accepted': bool(accepted), 'code': code, 'reason': reason}
        if view is not None:
            out['view_id'] = view.id
            out['n_obs'] = len(view.obs)
            out['n_known'] = getattr(view, 'n_known', None)
        out.update(self.stats())
        return out

    def _refresh(self):
        """Triangulate, bundle adjust, clean up, and retry unplaced views."""
        # Observations of LEDs that are not placed yet get a fresh chance:
        # they may have been rejected while the camera poses were still rough.
        for v in self.views:
            v.outliers = {l for l in v.outliers if l in self.points}
        for _ in range(3):
            self._triangulate_missing()
            self._bundle_adjust()
            self._reject_outliers()
            newly = [v for v in self.views if not v.registered and self._register(v)]
            if not newly:
                break
        self._triangulate_missing()

    def _try_initialize(self, optimize=True):
        K = self.K()
        best = None
        n = len(self.views)
        for i in range(n):
            for j in range(i + 1, n):
                a, b = self.views[i], self.views[j]
                common = [l for l in a.obs if l in b.obs]
                if len(common) < MIN_INIT_COMMON:
                    continue
                p1 = np.array([a.obs[l] for l in common])
                p2 = np.array([b.obs[l] for l in common])
                E, mask = cv2.findEssentialMat(p1, p2, K, method=cv2.RANSAC,
                                               prob=0.999, threshold=1.5)
                if E is None or E.shape[0] < 3:
                    continue
                E = E[:3]
                n_in, R, t, mask = cv2.recoverPose(E, p1, p2, K, mask=mask)
                inl = mask.ravel() > 0
                if n_in < MIN_INIT_COMMON:
                    continue
                X = self._triangulate_pair(K, np.eye(3), np.zeros(3), R, t.ravel(),
                                           p1[inl], p2[inl])
                c2 = -R.T @ t.ravel()
                r1 = X / np.linalg.norm(X, axis=1, keepdims=True)
                r2 = X - c2
                r2 /= np.linalg.norm(r2, axis=1, keepdims=True)
                angle = np.degrees(np.median(np.arccos(np.clip((r1 * r2).sum(1), -1, 1))))
                if angle < 4.0:
                    continue
                # prefer many inliers with a healthy baseline
                score = n_in * min(angle, 20.0)
                if best is None or score > best[0]:
                    best = (score, a, b, R, t.ravel())

        if best is None:
            return False

        _, a, b, R, t = best
        a.rvec, a.tvec = np.zeros(3), np.zeros(3)
        b.rvec, b.tvec = cv2.Rodrigues(R)[0].ravel(), t.copy()
        self._triangulate_missing()
        if len(self.points) < MIN_INIT_COMMON:
            a.rvec = a.tvec = b.rvec = b.tvec = None
            self.points = {}
            return False
        for v in self.views:
            if not v.registered:
                self._register(v)
        if optimize:
            self._refresh()
        return True

    @staticmethod
    def _triangulate_pair(K, R1, t1, R2, t2, p1, p2):
        P1 = K @ np.hstack([R1, t1.reshape(3, 1)])
        P2 = K @ np.hstack([R2, t2.reshape(3, 1)])
        Xh = cv2.triangulatePoints(P1, P2, p1.T.astype(float), p2.T.astype(float))
        return (Xh[:3] / Xh[3]).T

    def _register(self, view):
        known = [l for l in view.obs if l in self.points and l not in view.outliers]
        if len(known) < MIN_PNP_POINTS:
            return False
        obj = np.array([self.points[l] for l in known], dtype=float)
        img = np.array([view.obs[l] for l in known], dtype=float)
        K = self.K()
        thr = max(4.0, 0.006 * max(self.size))
        ok, rvec, tvec, inliers = cv2.solvePnPRansac(
            obj, img, K, None, iterationsCount=300, reprojectionError=thr,
            confidence=0.999, flags=cv2.SOLVEPNP_EPNP)
        if not ok or inliers is None:
            return False
        inliers = inliers.ravel()
        if len(inliers) < max(MIN_PNP_POINTS, 0.3 * len(known)):
            return False
        rvec, tvec = cv2.solvePnPRefineLM(obj[inliers], img[inliers], K, None, rvec, tvec)
        view.rvec, view.tvec = rvec.ravel(), tvec.ravel()
        inlier_set = {known[i] for i in inliers}
        view.outliers |= {l for l in known if l not in inlier_set}
        return True

    def _triangulate_missing(self):
        K = self.K()
        reg = [v for v in self.views if v.registered]
        cams = {v.id: (K @ np.hstack([v.R(), v.tvec.reshape(3, 1)]), v) for v in reg}
        candidates = set()
        for v in reg:
            candidates.update(l for l in v.obs if l not in self.points)
        thr = max(5.0, 0.008 * max(self.size))  # same as _reject_outliers
        for led in candidates:
            views = [v for v in reg if led in v.obs and led not in v.outliers]
            while len(views) >= 2:
                X = self._dlt([cams[v.id][0] for v in views], [v.obs[led] for v in views])
                errs = [self._reproj_err(cams[v.id][0], X, v.obs[led]) for v in views]
                worst = int(np.argmax(errs))
                if errs[worst] <= thr:
                    if self._max_angle(X, views) >= MIN_TRI_ANGLE:
                        self.points[led] = X
                    break
                views[worst].outliers.add(led)
                views.pop(worst)

    @staticmethod
    def _dlt(Ps, uvs):
        A = []
        for P, (x, y) in zip(Ps, uvs):
            A.append(x * P[2] - P[0])
            A.append(y * P[2] - P[1])
        _, _, Vt = np.linalg.svd(np.array(A))
        X = Vt[-1]
        return X[:3] / X[3]

    @staticmethod
    def _reproj_err(P, X, uv):
        p = P @ np.append(X, 1.0)
        if p[2] <= 0:
            return np.inf
        return float(np.hypot(p[0] / p[2] - uv[0], p[1] / p[2] - uv[1]))

    @staticmethod
    def _max_angle(X, views):
        rays = np.array([X - v.center() for v in views])
        rays /= np.linalg.norm(rays, axis=1, keepdims=True)
        cos = np.clip(rays @ rays.T, -1, 1)
        return float(np.degrees(np.arccos(cos.min())))

    def _point_quality(self, led):
        views = [v for v in self.views
                 if v.registered and led in v.obs and led not in v.outliers]
        if len(views) < 2:
            return len(views), 0.0
        return len(views), self._max_angle(self.points[led], views)

    def _observations(self):
        reg = [v for v in self.views if v.registered]
        leds = sorted(self.points)
        pidx = {l: i for i, l in enumerate(leds)}
        cam_i, pt_i, uv = [], [], []
        for ci, v in enumerate(reg):
            for l in v.inlier_leds():
                if l in pidx:
                    cam_i.append(ci)
                    pt_i.append(pidx[l])
                    uv.append(v.obs[l])
        return reg, leds, np.array(cam_i, int), np.array(pt_i, int), np.array(uv, float).reshape(-1, 2)

    def _project(self, rvecs, tvecs, pts, f, cam_i, pt_i):
        p = rotate(pts[pt_i], rvecs[cam_i]) + tvecs[cam_i]
        w, h = self.size
        return np.column_stack([f * p[:, 0] / p[:, 2] + w / 2.0,
                                f * p[:, 1] / p[:, 2] + h / 2.0]), p[:, 2]

    def _rms(self):
        if not self.initialized:
            return None
        reg, leds, cam_i, pt_i, uv = self._observations()
        if len(uv) == 0:
            return None
        rvecs = np.array([v.rvec for v in reg])
        tvecs = np.array([v.tvec for v in reg])
        pts = np.array([self.points[l] for l in leds])
        proj, _ = self._project(rvecs, tvecs, pts, self.f, cam_i, pt_i)
        return float(np.sqrt(np.mean(np.sum((proj - uv) ** 2, axis=1))))

    def _bundle_adjust(self, max_nfev=40):
        reg, leds, cam_i, pt_i, uv = self._observations()
        nc, npt, m = len(reg), len(leds), len(uv)
        if nc < 2 or npt < 6 or m < 20:
            return
        # view 0 of the registered set is held fixed (gauge); scale floats
        ref = 0
        rvecs0 = np.array([v.rvec for v in reg])
        tvecs0 = np.array([v.tvec for v in reg])
        pts0 = np.array([self.points[l] for l in leds])
        free = [c for c in range(nc) if c != ref]
        col_of = {c: k for k, c in enumerate(free)}
        ncp = 6 * len(free)

        x0 = np.concatenate([np.hstack([rvecs0[free], tvecs0[free]]).ravel(),
                             pts0.ravel(), [self.f]])

        def unpack(x):
            rv, tv = rvecs0.copy(), tvecs0.copy()
            cp = x[:ncp].reshape(-1, 6)
            rv[free], tv[free] = cp[:, :3], cp[:, 3:]
            pts = x[ncp:ncp + 3 * npt].reshape(-1, 3)
            return rv, tv, pts, x[-1]

        def residuals(x):
            rv, tv, pts, f = unpack(x)
            proj, _ = self._project(rv, tv, pts, f, cam_i, pt_i)
            return (proj - uv).ravel()

        # analytic, sparse Jacobian (numerical differencing is ~4x slower,
        # which matters on a Raspberry Pi)
        rows_u = 2 * np.arange(m)
        cam_free = cam_i != ref
        cam_col = np.array([col_of.get(c, 0) for c in cam_i]) * 6
        pt_col = ncp + pt_i * 3
        f_col = len(x0) - 1

        def jac(x):
            rv, tv, pts, f = unpack(x)
            Rs = np.empty((nc, 3, 3))
            dRs = np.empty((nc, 3, 3, 3))   # [cam, k, i, j] = dR_ij / dr_k
            for c in range(nc):
                R, J = cv2.Rodrigues(rv[c])
                Rs[c] = R
                dRs[c] = J.reshape(3, 3, 3)
            P = pts[pt_i]
            Xc = np.einsum('nij,nj->ni', Rs[cam_i], P) + tv[cam_i]
            x_, y_, z = Xc[:, 0], Xc[:, 1], Xc[:, 2]
            iz = 1.0 / z
            # d(u, v) / d(camera-frame point): (m, 2, 3)
            D = np.zeros((m, 2, 3))
            D[:, 0, 0] = f * iz
            D[:, 0, 2] = -f * x_ * iz * iz
            D[:, 1, 1] = f * iz
            D[:, 1, 2] = -f * y_ * iz * iz
            d_pt = D @ Rs[cam_i]                                   # (m, 2, 3)
            d_rot = np.einsum('nab,nkbj,nj->nak', D, dRs[cam_i], P)  # (m, 2, 3)
            d_tr = D                                               # (m, 2, 3)
            d_f = np.column_stack([x_ * iz, y_ * iz])              # (m, 2)

            r_all, c_all, v_all = [], [], []
            for a in range(2):
                r = rows_u + a
                for k in range(3):
                    r_all += [r, r[cam_free], r[cam_free]]
                    c_all += [pt_col + k, cam_col[cam_free] + k, cam_col[cam_free] + 3 + k]
                    v_all += [d_pt[:, a, k], d_rot[cam_free, a, k], d_tr[cam_free, a, k]]
                r_all.append(r)
                c_all.append(np.full(m, f_col))
                v_all.append(d_f[:, a])
            return coo_matrix((np.concatenate(v_all),
                               (np.concatenate(r_all), np.concatenate(c_all))),
                              shape=(2 * m, len(x0))).tocsr()

        try:
            res = least_squares(residuals, x0, jac=jac, x_scale='jac',
                                loss='huber', f_scale=2.0, method='trf',
                                max_nfev=max_nfev, tr_solver='lsmr')
        except Exception as e:
            print('[calibration] bundle adjustment failed: {}'.format(e))
            return

        rv, tv, pts, f = unpack(res.x)
        if not (0.2 * max(self.size) < f < 5 * max(self.size)):
            return  # diverged, keep previous estimate
        for c, v in enumerate(reg):
            v.rvec, v.tvec = rv[c].copy(), tv[c].copy()
        for i, l in enumerate(leds):
            self.points[l] = pts[i].copy()
        self.f = float(f)

    def _reject_outliers(self):
        reg, leds, cam_i, pt_i, uv = self._observations()
        if len(uv) == 0:
            return
        rvecs = np.array([v.rvec for v in reg])
        tvecs = np.array([v.tvec for v in reg])
        pts = np.array([self.points[l] for l in leds])
        proj, depth = self._project(rvecs, tvecs, pts, self.f, cam_i, pt_i)
        err = np.hypot(*(proj - uv).T)
        thr = max(5.0, 0.008 * max(self.size))
        bad = (err > thr) | (depth <= 0)
        for k in np.nonzero(bad)[0]:
            reg[cam_i[k]].outliers.add(leds[pt_i[k]])
        # drop points no longer supported by two views
        for l in list(self.points):
            n, angle = self._point_quality(l)
            if n < 2 or angle < MIN_TRI_ANGLE:
                del self.points[l]
        # drop views that lost their footing
        for v in reg:
            if sum(1 for l in v.inlier_leds() if l in self.points) < MIN_PNP_POINTS // 2:
                v.rvec = v.tvec = None

    # --------------------------------------------------------------- export

    def world_frame(self):
        """Rotation + origin mapping reconstruction space to tree space
        (z up, x towards the first registered camera)."""
        reg = [v for v in self.views if v.registered]
        ups = []
        for v in reg:
            up_cam = v.up if v.up is not None else np.array([0.0, -1.0, 0.0])
            ups.append(v.R().T @ (up_cam / np.linalg.norm(up_cam)))
        z = np.mean(ups, axis=0)
        z /= np.linalg.norm(z)

        pts = np.array(list(self.points.values()))
        # horizontal centre of the tree (median is robust to stray points)
        flat = pts - np.outer(pts @ z, z)
        origin = np.median(flat, axis=0)

        c0 = reg[0].center() - origin
        x = c0 - (c0 @ z) * z
        if np.linalg.norm(x) < 1e-9:
            x = np.cross(z, [1.0, 0, 0])
        x /= np.linalg.norm(x)
        y = np.cross(z, x)
        return np.vstack([x, y, z]), origin

    def export(self):
        if len(self.points) < 4:
            raise ValueError('not enough LEDs triangulated to export')
        Rw, origin = self.world_frame()
        leds = sorted(self.points)
        P = (np.array([self.points[l] for l in leds]) - origin) @ Rw.T

        # discard stray points far outside the robust extent of the tree
        lo, hi = np.percentile(P, 2, axis=0), np.percentile(P, 98, axis=0)
        span = hi - lo
        keep = np.all((P > lo - 0.5 * span) & (P < hi + 0.5 * span), axis=1)
        known = {l: P[i] for i, l in enumerate(leds) if keep[i]}

        K = np.array(list(known.values()))
        zmin, zmax = K[:, 2].min(), K[:, 2].max()
        height = max(zmax - zmin, 1e-9)

        world = [None] * self.nled
        for l, p in known.items():
            world[l] = [p[0] / height, p[1] / height, (p[2] - zmin) / height]

        missing = [i for i in range(self.nled) if world[i] is None]
        world = fill_along_chain(world)

        W = np.array(world)
        absmax = max(np.abs(W[:, 0]).max(), np.abs(W[:, 1]).max(), 1e-9)
        coords = np.column_stack([W[:, 0] / absmax, W[:, 1] / absmax, W[:, 2] * 2 - 1])

        return {
            'coords': np.round(coords, 5).tolist(),
            'world': np.round(W, 5).tolist(),
            'missing': missing,
            'nled': self.nled,
            'bounding_box': {'min': [-1, -1, -1], 'max': [1, 1, 1]},
            'calibration': self.stats(),
        }

    def preview_points(self):
        """Known points in tree space, scaled to height 1, for the phone preview."""
        if len(self.points) < 4 or not any(v.registered for v in self.views):
            return []
        Rw, origin = self.world_frame()
        leds = sorted(self.points)
        P = (np.array([self.points[l] for l in leds]) - origin) @ Rw.T
        zmin = np.percentile(P[:, 2], 1)
        h = max(np.percentile(P[:, 2], 99) - zmin, 1e-9)
        P[:, 2] -= zmin
        P /= h
        s = self.status()
        return [[int(l), round(float(p[0]), 4), round(float(p[1]), 4), round(float(p[2]), 4),
                 int(s[l])] for l, p in zip(leds, P)]

    # -------------------------------------------------------------- session

    def to_session(self):
        return {'nled': self.nled, 'views': [v.to_dict() for v in self.views]}

    @classmethod
    def from_session(cls, data, focal=None):
        rec = cls(data['nled'], focal=focal)
        for v in data['views']:
            rec.add_view(v['obs'], v['size'], v.get('up'), optimize=False)
        rec.optimize()
        return rec


def fill_along_chain(coords):
    """Fill None entries by interpolating between the nearest known LEDs on
    the wire (LEDs are chained, so index neighbours are physical neighbours)."""
    n = len(coords)
    known = [i for i in range(n) if coords[i] is not None]
    if not known:
        return [[0.0, 0.0, 0.0]] * n
    out = list(coords)
    for i in range(n):
        if out[i] is not None:
            continue
        prev = max((k for k in known if k < i), default=None)
        nxt = min((k for k in known if k > i), default=None)
        if prev is None:
            out[i] = list(coords[nxt])
        elif nxt is None:
            out[i] = list(coords[prev])
        else:
            a = (i - prev) / (nxt - prev)
            out[i] = [p + a * (q - p) for p, q in zip(coords[prev], coords[nxt])]
    return out
