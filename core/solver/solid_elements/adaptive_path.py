"""Explicit path increment memory, kept separate from legacy recursion."""

from dataclasses import dataclass, field
import math


class AdaptiveStepLimit(RuntimeError):
    pass


@dataclass
class AdaptivePathController:
    initial_fraction: float = .01
    maximum_fraction: float = .05
    minimum_fraction: float = 1e-4
    target_iterations: int = 6
    growth: float = 1.5
    onset_limiting: bool = False
    onset_fraction: float = .001
    onset_steps: int = 5
    initial: float = 0.0
    final: float = 1.0
    current: float = field(init=False)
    increment: float = field(init=False)
    accepted_increments: list = field(default_factory=list, init=False)
    rejected_increments: list = field(default_factory=list, init=False)
    onset_remaining: int = field(default=0, init=False)
    onset_detected: bool = field(default=False, init=False)
    maximum_inviscid_damage: float = field(default=0., init=False)
    _proposal: float | None = field(default=None, init=False)

    def __post_init__(self):
        for name in ('initial_fraction', 'maximum_fraction', 'minimum_fraction', 'onset_fraction'):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name} must be finite and positive')
        if not self.minimum_fraction <= self.initial_fraction <= self.maximum_fraction <= 1:
            raise ValueError('Require minimum <= initial <= maximum path fraction <= 1')
        if isinstance(self.growth, bool) or not math.isfinite(self.growth) or not 1 <= self.growth <= 1.5:
            raise ValueError('Adaptive increment growth must lie in [1, 1.5]')
        for name in ('target_iterations', 'onset_steps'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f'{name} must be a positive integer')
        if not math.isfinite(self.initial) or not math.isfinite(self.final) or self.initial == self.final:
            raise ValueError('Adaptive path requires distinct finite endpoints')
        if not isinstance(self.onset_limiting, bool):
            raise ValueError('onset_limiting must be a boolean')
        if self.onset_limiting and self.onset_fraction < self.minimum_fraction:
            raise ValueError('Damage-onset cap must not be below the minimum path increment')
        self.current = float(self.initial)
        self.increment = float(self.initial_fraction)

    @property
    def complete(self):
        return self.current == self.final

    def propose(self):
        if self.complete:
            return None
        remaining = abs(self.final-self.current)
        step = min(self.increment, self.maximum_fraction)
        if self.onset_remaining > 0:
            step = min(step, self.onset_fraction)
        if step >= remaining:
            self._proposal = float(self.final)
        else:
            direction = 1. if self.final > self.current else -1.
            self._proposal = self.current+direction*step
        return self._proposal

    def seed_damage(self, maximum_inviscid_damage, previous_history=None):
        """Resume onset memory without inventing a new onset in a later case."""
        damage = float(maximum_inviscid_damage)
        if not math.isfinite(damage) or not 0 <= damage <= 1:
            raise ValueError('Maximum inviscid damage must lie in [0, 1]')
        self.maximum_inviscid_damage = damage
        self.onset_detected = damage > 0
        if previous_history is not None:
            remaining = previous_history.get('onset_remaining',0)
            if isinstance(remaining,bool) or not isinstance(remaining,int) or not 0 <= remaining <= self.onset_steps:
                raise ValueError('Invalid continued damage-onset memory')
            detected = previous_history.get('damage_onset_detected',self.onset_detected)
            if not isinstance(detected,bool): raise ValueError('Invalid continued damage-onset latch')
            self.onset_detected = damage > 0 or detected
            self.onset_remaining = remaining if self.onset_limiting else 0
            previous_damage = float(previous_history.get('maximum_inviscid_damage',damage))
            if not math.isfinite(previous_damage) or not 0 <= previous_damage <= 1:
                raise ValueError('Invalid continued maximum inviscid damage')
            self.maximum_inviscid_damage = max(damage,previous_damage)
            increment = float(previous_history.get('next_increment',self.increment))
            if not math.isfinite(increment) or increment <= 0:
                raise ValueError('Invalid continued adaptive increment')
            self.increment = min(self.maximum_fraction,max(self.minimum_fraction,increment))

    def accepted(self, target, iterations, maximum_inviscid_damage=0.):
        if self._proposal is None or target != self._proposal:
            raise ValueError('Accepted adaptive target differs from its current proposal')
        if isinstance(iterations, bool) or int(iterations) != iterations or iterations < 0:
            raise ValueError('Accepted iteration count must be nonnegative')
        damage = float(maximum_inviscid_damage)
        if not math.isfinite(damage) or not 0 <= damage <= 1:
            raise ValueError('Maximum inviscid damage must lie in [0, 1]')
        actual = abs(float(target)-self.current)
        self.accepted_increments.append(actual)
        self.current = float(target)
        # Remember the accepted increment after a cutback. Easy convergence
        # grows it by at most 1.5; difficult convergence halves it.
        if iterations < self.target_iterations:
            self.increment = min(self.maximum_fraction, max(self.minimum_fraction, actual*self.growth))
        elif iterations > 1.5*self.target_iterations:
            self.increment = max(self.minimum_fraction, actual*.5)
        else:
            self.increment = min(self.maximum_fraction, max(self.minimum_fraction, actual))
        if self.onset_limiting and not self.onset_detected and damage > self.maximum_inviscid_damage:
            self.onset_detected = True
            self.onset_remaining = self.onset_steps
        elif self.onset_remaining > 0:
            self.onset_remaining -= 1
        self.maximum_inviscid_damage = max(self.maximum_inviscid_damage, damage)
        self._proposal = None

    def rejected(self):
        if self._proposal is None:
            raise ValueError('No proposed adaptive increment is available to reject')
        actual = abs(self._proposal-self.current)
        self.rejected_increments.append(actual)
        smaller = actual*.5
        self._proposal = None
        if smaller < self.minimum_fraction:
            raise AdaptiveStepLimit('Adaptive cutback reached the minimum path increment')
        self.increment = smaller

    def metadata(self):
        return {'accepted_increments': list(self.accepted_increments),
                'rejected_increments': list(self.rejected_increments),
                'next_increment': self.increment, 'current': self.current, 'final': self.final,
                'damage_onset_detected': self.onset_detected, 'onset_remaining': self.onset_remaining,
                'maximum_inviscid_damage': self.maximum_inviscid_damage}
