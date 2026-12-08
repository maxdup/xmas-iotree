"""
Re-solve a saved live calibration session offline (no tree needed), e.g. on a
laptop with data/calibration_session.json copied from the Pi.

    python solve_session.py -i calibration_session.json -o coordinates.json

The output has the same format as the live engine's data/coordinates.json;
copy it to data/coordinates.json on the Pi.
"""

import argparse
import json

from sfm import Reconstruction

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Re-solve a live calibration session')
    parser.add_argument('-i', '--input', default='calibration_session.json')
    parser.add_argument('-o', '--output', default='coordinates.json')
    parser.add_argument('-f', '--focal', type=float, default=None,
                        help='initial focal length in pixels of the processed frames')
    args = parser.parse_args()

    with open(args.input) as f:
        session = json.load(f)
    rec = Reconstruction.from_session(session, focal=args.focal)
    out = rec.export()
    print(json.dumps(out['calibration']))
    print('{} LEDs interpolated along the wire'.format(len(out['missing'])))
    with open(args.output, 'w') as f:
        json.dump(out, f)
