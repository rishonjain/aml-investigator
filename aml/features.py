"""Features for one transfer, using only what happened in the 24 hours before it.
Training and the live detector both call this, so they cannot drift apart."""
from collections import Counter, defaultdict, deque
from math import log1p

CURRENCIES = ["US Dollar", "Euro", "Swiss Franc", "Yuan", "Shekel", "Rupee", "UK Pound", "Yen", "Ruble",
              "Australian Dollar", "Canadian Dollar", "Mexican Peso", "Saudi Riyal", "Brazil Real", "Bitcoin"]
FORMATS = ["ACH", "Cheque", "Credit Card", "Wire", "Cash", "Reinvestment", "Bitcoin"]
NAMES = ["amount", "currency", "format", "same_bank", "self_transfer", "hour",
         "src_out_n", "src_out_peers", "src_out_amount", "src_in_n", "src_in_peers", "passthrough",
         "dst_in_n", "dst_in_peers", "dst_out_n", "pair_n", "back_n"]


class Side:
    """One account's recent transfers in one direction."""

    def __init__(self):
        self.q, self.peers, self.totals = deque(), Counter(), defaultdict(float)

    def trim(self, cutoff):
        while self.q and self.q[0][0] < cutoff:
            _, peer, amount, currency = self.q.popleft()
            self.totals[currency] -= amount
            self.peers[peer] -= 1
            if not self.peers[peer]:
                del self.peers[peer]
        if not self.q:
            self.totals.clear()

    def add(self, ts, peer, amount, currency):
        self.q.append((ts, peer, amount, currency))
        self.peers[peer] += 1
        self.totals[currency] += amount


class Features:
    def __init__(self):
        self.sent, self.received = defaultdict(Side), defaultdict(Side)

    def __call__(self, ts, src, dst, amount, currency, fmt):
        """Return the row for this transfer, then remember it. Calls must be in time order."""
        src_out, src_in = self.sent[src], self.received[src]
        dst_out, dst_in = self.sent[dst], self.received[dst]
        for side in (src_out, src_in, dst_out, dst_in):
            side.trim(ts - 86400)
        incoming = src_in.totals.get(currency, 0)
        row = [
            log1p(amount), CURRENCIES.index(currency) if currency in CURRENCIES else -1,
            FORMATS.index(fmt) if fmt in FORMATS else -1,
            src.split("_")[0] == dst.split("_")[0], src == dst, ts % 86400 // 3600,
            len(src_out.q), len(src_out.peers), log1p(max(src_out.totals.get(currency, 0), 0)),
            len(src_in.q), len(src_in.peers), min(amount / incoming, 100) if incoming > 1e-7 else -1,
            len(dst_in.q), len(dst_in.peers), len(dst_out.q),
            src_out.peers.get(dst, 0), src_in.peers.get(dst, 0),
        ]
        src_out.add(ts, dst, amount, currency)
        dst_in.add(ts, src, amount, currency)
        return row
