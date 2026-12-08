"""
Blink protocol shared by the LED engine (Pi) and the phone decoder (browser).

Every LED blinks its own index at the same time, so a single camera position
identifies every visible LED in one cycle (~3 s).

A cycle is a sequence of slots of SLOT_MS each:

    ON ON OFF OFF | d0a d0b | d1a d1b | ... | dNa dNb

- Sync: two slots with every LED on, then two with every LED off. The ON->OFF
  edge is the only moment the lit count drops to ~zero, so the phone finds it
  from the lit dot count alone, without a shared clock with the Pi. The ON
  frame is also where the phone records each LED's image position.
- Data: the LED index, most significant bit first, followed by one even-parity
  bit. Each bit is Manchester-coded: 1 -> (on, off), 0 -> (off, on).
  Exactly half the LEDs are lit in every data slot, and any single misread
  slot yields an invalid (on, on) or (off, off) pair, which the decoder rejects.

The browser implementation lives in webapp/src/calibrate/vision.mjs; keep both
in sync. The phone gets these parameters from GET /api/calibration/protocol.
"""

SLOT_MS = 125
SYNC = (1, 1, 0, 0)


def id_bits(nled):
    return max(1, (nled - 1).bit_length())


def code_bits(nled):
    # id bits + 1 parity bit
    return id_bits(nled) + 1


def cycle_slots(nled):
    return len(SYNC) + 2 * code_bits(nled)


def led_code(i, nled):
    """The bits sent for LED i (id MSB first, then even parity)."""
    n = id_bits(nled)
    bits = [(i >> (n - 1 - b)) & 1 for b in range(n)]
    bits.append(sum(bits) % 2)
    return bits


def led_symbols(i, nled):
    """On/off value of LED i for each data slot."""
    out = []
    for b in led_code(i, nled):
        out.extend((1, 0) if b else (0, 1))
    return out


def slot_states(nled):
    """states[slot][led] -> 0/1 for a whole cycle."""
    symbols = [led_symbols(i, nled) for i in range(nled)]
    states = [[s] * nled for s in SYNC]
    for k in range(2 * code_bits(nled)):
        states.append([symbols[i][k] for i in range(nled)])
    return states


def protocol_dict(nled, slot_ms=SLOT_MS):
    return {
        'nled': nled,
        'slot_ms': slot_ms,
        'sync': list(SYNC),
        'id_bits': id_bits(nled),
        'parity': 'even',
        'encoding': 'manchester',
        'cycle_slots': cycle_slots(nled),
    }
