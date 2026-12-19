#!/usr/bin/env python3
"""Smallest possible launcher-friendly app. Esc (or closing the window) exits with 0, which returns to the launcher.
F9 exits with 75, which asks the launcher to start this app again. Anything else non-zero shows as a crash note."""
import os
import sys
import time

import pygame

pygame.init()
flags = 0 if os.environ.get("SDL_VIDEODRIVER") == "dummy" else pygame.FULLSCREEN | pygame.SCALED
scr = pygame.display.set_mode((1280, 720), flags)
font = pygame.font.Font(None, 56)
t0 = time.time()
code = None
while code is None:
    for ev in pygame.event.get():
        if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
            code = 0
        elif ev.type == pygame.KEYDOWN and ev.key == pygame.K_F9:
            code = 75
    scr.fill((20, 24, 32))
    scr.blit(font.render("Hello from %s - Esc returns to the launcher" % os.environ.get("BANDWAGON_APP_ID", "?"),
                         True, (230, 235, 245)), (60, 300))
    pygame.display.flip()
    if os.environ.get("HELLO_AUTOQUIT") and time.time() - t0 > float(os.environ["HELLO_AUTOQUIT"]):
        code = 0
    time.sleep(0.05)
pygame.quit()
sys.exit(code)
