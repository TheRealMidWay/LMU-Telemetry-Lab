"""Вендоренная копия TonyWhitley/pyRfactor2SharedMemory (лицензия MIT).

Источник: https://github.com/TonyWhitley/pyRfactor2SharedMemory (ветка master).
Вендорен минимальный набор: sharedMemoryAPI.py, rF2data.py, License.txt.

psutil — ОПЦИОНАЛЬНАЯ зависимость: нужна только проверке isRF2running()
через поиск PID процесса; primary-проверка доступности — isSharedMemoryAvailable()
(mmap), она требует только stdlib (ctypes/mmap).
"""
