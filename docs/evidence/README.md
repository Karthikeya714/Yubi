# Raw evidence kept for claims in the docs

* `battery-run-full.log`, `battery-run-100k.log` - console output of two benchmark runs made **while the laptop was on
  battery power** (commit `373b7f3`, working tree with an untracked new script). They are the source of the statement that the
  single-thread 100,000-conversation layer measured 335 conv/s and that engine throughput swung about 3x between sizes. The
  benchmark did not record the power source then; these figures were discarded and the runs repeated on AC power
  (see [../scaling-analysis.md](../scaling-analysis.md), section 5). The JSON/markdown outputs of those runs were overwritten.
