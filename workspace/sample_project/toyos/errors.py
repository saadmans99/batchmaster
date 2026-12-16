class SimulationError(RuntimeError):
    """The simulated system did something illegal (e.g. unlocking a mutex it does not own) or never finished."""
