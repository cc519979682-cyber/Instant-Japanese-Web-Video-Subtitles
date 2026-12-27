"""Retry an in-memory request once if our own local inference worker was lost.
No changes to shared/external servers or unrelated PIDs. A failed health check
alone is never a reason to kill a process.
"""
from __future__ import annotations
from dataclasses import dataclass,field
import logging
import threading
import time
from urllib.parse import urlsplit
import requests

log=logging.getLogger(__name__)

@dataclass
class LocalWorker:
    server: object
    relaunch: object
    lock: threading.Lock=field(default_factory=threading.Lock)
    last_restart: float = -1e9
    stopped: bool=False

    def recover(self, failed, fault=False):
        with self.lock:
            if self.stopped:
                return False
            if self.server.process is not failed:
                return self.server.process.poll() is None
            if time.monotonic()-self.last_restart<45:
                return False
            if not fault and failed.poll() is None:
                # A connection reset may arrive just before process exit.
                try:
                    failed.wait(timeout=.35)
                except TimeoutError:
                    return False
                except Exception:
                    if failed.poll() is None:
                        return False
            self.last_restart=time.monotonic()
            try:
                if failed.poll() is None:
                    if not fault:
                        return False
                    # This handle was created by the local ServerManager.
                    failed.terminate()
                    failed.wait(timeout=3)
                self.relaunch(self.server)
                log.warning("restarted local %s worker after inference error",self.server.name)
                return True
            except Exception as err:
                log.warning("worker recovery failed (%s)",type(err).__name__)
                return False

_local: dict[str,LocalWorker]={}

def attach(base_url, server, relaunch):
    url=base_url.rstrip('/')
    parts=urlsplit(url)
    if parts.scheme=='http' and parts.hostname=='127.0.0.1' and parts.port and not parts.path and not parts.username:
        _local[url]=LocalWorker(server,relaunch)

def detach(server):
    for key,worker in tuple(_local.items()):
        if worker.server is server:
            with worker.lock:
                worker.stopped=True
                if _local.get(key) is worker:
                    _local.pop(key,None)

def post(session,url,**kwargs):
    worker=_local.get(url.partition('/v1/')[0])
    if not worker:
        return session.post(url,**kwargs)
    process=worker.server.process
    # Avoid a slow Windows connect timeout if the child already exited.
    if process.poll() is not None and worker.recover(process):
        return session.post(url,**kwargs)
    try:
        response=session.post(url,**kwargs)
    except (requests.ConnectionError, requests.Timeout):
        if not worker.recover(process):
            raise
    else:
        if response.status_code!=500:
            return response
        message=response.text[:800].lower()
        if not any(p in message for p in ('errordevicelost','device lost on vulkan','vk_error_device_lost')):
            return response
        if not worker.recover(process,fault=True):
            return response
        response.close()
    return session.post(url,**kwargs)

