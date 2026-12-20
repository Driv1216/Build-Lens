"""Protected deterministic policy and write-ahead episode journal. No provider capability."""
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from itertools import combinations


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


class Episode:
    def __init__(self, scenario, path='/run/controller/episode.jsonl'):
        self.policy = scenario.get('exploration')
        self.scenario = scenario
        self.started = time.monotonic()
        self.journal = []
        self.attempted = set()
        self.surviving = {p['hypothesis'] for probe in (self.policy or {}).get('probes', []) for p in probe['predictions']}
        self.path = path
        self.values = {}

    def check(self):
        if time.monotonic() - self.started >= 120:
            raise ValueError('Episode deadline')
        if self.policy and datetime.now(timezone.utc) >= datetime.fromisoformat(self.policy['expires_at'].replace('Z', '+00:00')):
            raise ValueError('Exploration grant expired')

    def append(self, event):
        self.journal.append(event)
        # This directory and the controller are inaccessible to the application/browser.
        # A lost guest journal is an uncertain attempt; the host never redispatches it.
        with open(self.path, 'a', encoding='utf8') as target:
            target.write(json.dumps(event, sort_keys=True, separators=(',', ':')) + '\n')
            target.flush()
            os.fsync(target.fileno())

    def admit(self, action, selected=False):
        self.check()
        allowed = self.scenario['actions'] if not selected else [p['action'] for p in self.policy['probes']]
        if action not in allowed or action['id'] in self.attempted:
            raise ValueError('Concrete operation outside grant')
        if selected and sum(e.get('selected', False) for e in self.journal if e['kind'] == 'intent') >= self.policy['max_probes']:
            raise ValueError('Probe allowance exhausted')
        self.append({'kind': 'intent', 'sequence': len(self.journal) + 1, 'action': action['id'],
                     'request': digest(action), 'policy': digest({key: value for key, value in self.policy.items() if key != 'expires_at'} if self.policy else None),
                     'evidence': digest({key: digest(value) for key, value in self.values.items()}), 'selected': selected})
        self.attempted.add(action['id'])

    def observed(self, action, value):
        self.values[action['id']] = value
        self.append({'kind': 'observation', 'sequence': len(self.journal) + 1,
                     'action': action['id'], 'value': digest(value)})
        if self.policy:
            for probe in self.policy['probes']:
                if probe['action']['id'] == action['id']:
                    for prediction in probe['predictions']:
                        if prediction['value'] != digest(value):
                            self.surviving.discard(prediction['hypothesis'])

    def next(self):
        self.check()
        if not self.policy or sum(e.get('selected', False) for e in self.journal if e['kind'] == 'intent') >= self.policy['max_probes']:
            return None
        ranked = []
        for probe in self.policy['probes']:
            if probe['action']['id'] in self.attempted:
                continue
            predictions = [p for p in probe['predictions'] if p['hypothesis'] in self.surviving]
            distinctions = sum(a['value'] != b['value'] for a, b in combinations(predictions, 2))
            strength = min((p['strength'] for p in predictions), default=0)
            ranked.append((-distinctions, -strength, probe['cost'], probe['action']['id'], probe['action']))
        return min(ranked, key=lambda item: item[:4])[-1] if ranked else None

    def prefix(self, index, value):
        guards = (self.policy or {}).get('prefix_guards', [])
        if index < len(guards) and guards[index] != digest(value):
            raise ValueError('Reconstructed prefix observation changed')
