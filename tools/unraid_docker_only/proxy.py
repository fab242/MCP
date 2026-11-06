"""Read-only Docker MCP facade; no writer credential or approval database."""
from __future__ import annotations
from .core import Denied, allowed_targets, verified

class DockerFacade:
    def __init__(self, reader, authority, targets):
        self.reader = reader
        self.authority = authority
        self.targets = allowed_targets({'containers': targets})

    def docker_list_allowed(self):
        data = self.reader.execute('list')
        docker = data.get('docker')
        entries = docker.get('containers') if isinstance(docker, dict) else None
        if not isinstance(entries, list):
            raise Denied('Invalid container inventory')
        index = {x.get('id'): x for x in entries if isinstance(x, dict)}
        return [verified(index[cid], name, cid) for name, cid in self.targets.items() if cid in index]

    def docker_get_status(self, name):
        if type(name) is not str or name not in self.targets:
            raise Denied('Not an allowed container')
        cid = self.targets[name]
        data = self.reader.execute('get', cid)
        docker = data.get('docker')
        return verified(docker.get('container') if isinstance(docker, dict) else None, name, cid)

    def _write(self, name, action, request_id):
        current = self.docker_get_status(name)
        result = self.authority.execute(name=name, action=action, request_id=request_id)
        return verified(result, name, current['id'])

    def docker_start_allowed(self, name, request_id):
        return self._write(name, 'start', request_id)

    def docker_stop_allowed(self, name, request_id):
        return self._write(name, 'stop', request_id)
