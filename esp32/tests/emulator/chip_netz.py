# Läuft im Chip: PPP über die zweite serielle Leitung statt WLAN. Ein Faden pumpt sie, weil getaddrinfo das Programm anhält.
import _thread
import time

import machine
import network


def an():
    uart = machine.UART(1, 921600, tx=17, rx=18, rxbuf=32768, txbuf=16384)
    ppp = network.PPP(uart)
    ppp.connect()

    def pumpe():
        while True:
            ppp.poll()
            time.sleep_ms(20)  # kürzer bremst der Faden das ganze Programm auf ein Achtel und weniger
    _thread.start_new_thread(pumpe, ())
    t = time.ticks_ms()
    while ppp.ifconfig()[0] == "0.0.0.0" and time.ticks_diff(time.ticks_ms(), t) < 15000:
        time.sleep_ms(20)
    return ppp
