# Reuse the historical timing harness without its command-line entry point.
from pathlib import Path

source = Path(__file__).resolve().parents[1] / 'probe.py'
src, marker, _ = source.read_text().partition('\nstarted = perf_counter()\n')
anchor = "                if self.model == 'fifo2'"
assert marker and src.count(anchor) == 1
rule = """                if (self.model == 'protect' and i and peer == self.pending[0][2]
                        and self.pending[0][0] in self.running and peer in self.running.values()):
                    continue
"""
namespace = {}
exec(compile(src.replace(anchor, rule + anchor), 'finite-case', 'exec'), namespace)
print('N model peak_silent attempts_silent successes_fast other_ms shared_max_ms shared_ms_in_order')
for model in ('cap2', 'protect'):
    namespace['fairness'](16, model)
