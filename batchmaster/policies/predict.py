"""Run-time prediction by exponential averaging, per job name.

tau(n+1) = alpha * t(n) + (1 - alpha) * tau(n), where t(n) is the measured run time of the n-th job with
that name. alpha = 0.5 weighs the latest run and the history equally. Jobs that are never measured
(no history yet) fall back to the user's --estimate or to the policy's default guess.
"""


class BurstPredictor:
    def __init__(self, alpha=0.5, history=None):
        if not 0 <= alpha <= 1:
            raise ValueError("alpha must be between 0 and 1")
        self.alpha = alpha
        self.tau = dict(history or {})      # name -> current prediction (seconds)
        self.samples = {}                   # name -> number of runs observed (this session)

    def predict(self, name):
        return self.tau.get(name)

    def observe(self, name, actual):
        old = self.tau.get(name)
        self.tau[name] = actual if old is None else self.alpha * actual + (1 - self.alpha) * old
        self.samples[name] = self.samples.get(name, 0) + 1
        return self.tau[name]

    def to_dict(self):
        return dict(self.tau)
