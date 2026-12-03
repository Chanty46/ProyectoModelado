"""
Nodo central (Pico W #1) en MicroPython.
Maneja sensores T/H, luz PWM, LED RGB, botón táctil, melodías y audio PCM.
Para subir a la placa: copia `common/`, este archivo como `main.py` y `secrets.py`.
"""

from common.device_runtime import DeviceNode, run
from common.hal import (
    IS_MICROPYTHON,
    DigitalPinAdapter,
    PwmOutputAdapter,
    TemperatureHumiditySensorAdapter,
    b64decode,
    ticks_diff,
    ticks_ms,
)
from common.pins import CENTRAL_PINS

ENV_SUSTAIN_MS = 10000
TOUCH_DEBOUNCE_MS = 300
# TODO-HW: ajustar con sonómetro + potenciómetro del PAM8403 para no superar 65 dBA (RNF08)
MAX_TONE_DUTY = 32768  # 50 %: volumen máximo útil (100 % sería una línea plana, sin sonido)
ALARM_TONES = ((880, 400), (660, 400))
MODE_COLORS = {"monitoreo": "green", "atencion": "yellow", "alarma": "red"}
RGB_MAP = {
    "green": (0, 1, 0),
    "yellow": (1, 1, 0),
    "red": (1, 0, 0),
    "blue": (0, 0, 1),
    "off": (0, 0, 0),
}
MAX_AUDIO_QUEUE_BYTES = 8 * 1280  # ~1.3 s a 8 kHz; lo demás se descarta para no agotar la RAM
MAX_AUDIO_CHUNK_BYTES = 1280


class IntercomAudioPlayer:
    """
    Reproduce PCM u8 escribiendo cada muestra en el duty del PWM desde un temporizador.
    Mejoras de la maqueta para que la voz suene más limpia:
    - Espera ~200 ms de audio antes de empezar (absorbe los saltos de la red).
    - Si se acaba el audio entre bloques, mantiene el PWM a la mitad (silencio) en vez de
      apagarlo, para no producir "clics"; solo se detiene tras 0.6 s sin datos.
    - Compacta la cola para que no crezca durante una conversación larga.
    - En la interrupción usa el PWM de MicroPython directamente (más rápido).
    TODO-HW: verificar en la Pico que el callback a 8 kHz no pierda muestras.
    """

    PREBUFFER_SAMPLES = 1600      # 200 ms a 8 kHz
    START_AFTER_MS = 250          # bloques cortos (tono de prueba) arrancan igual tras 250 ms
    IDLE_STOP_SAMPLES = 4800      # 0.6 s a 8 kHz sin datos -> se detiene
    COMPACT_AT = 4096
    MID_DUTY = 128 << 8

    def __init__(self, pwm, carrier_hz):
        """Inicializa la cola de muestras y el temporizador de reproducción."""
        self.pwm = pwm
        self.carrier_hz = carrier_hz
        self._raw = getattr(pwm, "_pwm", None)
        self._queue = bytearray()
        self._pos = 0
        self._timer = None
        self._rate = 8000
        self._starved = 0
        self._first_ms = None
        self.samples_received = 0

    @property
    def active(self):
        """Indica si el intercomunicador está usando el canal de audio."""
        return self._timer is not None or self._pos < len(self._queue)

    def _irq_off(self):
        if IS_MICROPYTHON:
            import machine  # type: ignore
            return machine.disable_irq()
        return None

    def _irq_on(self, state):
        if IS_MICROPYTHON:
            import machine  # type: ignore
            machine.enable_irq(state)

    def enqueue(self, pcm, rate_hz):
        """Encola un bloque PCM u8; la reproducción arranca con ~200 ms acumulados."""
        state = self._irq_off()
        try:
            if self._pos >= self.COMPACT_AT or (self._pos and self._pos >= len(self._queue)):
                self._queue = self._queue[self._pos:]
                self._pos = 0
            pending_len = len(self._queue) - self._pos
            if pending_len + len(pcm) > MAX_AUDIO_QUEUE_BYTES:
                return False
            self._queue.extend(pcm)
        finally:
            self._irq_on(state)
        self.samples_received += len(pcm)
        self._rate = int(rate_hz) or 8000
        if self._first_ms is None:
            self._first_ms = ticks_ms()
        if len(self._queue) - self._pos >= self.PREBUFFER_SAMPLES:
            self._start()
        return True

    def service(self, now_ms):
        """Llamado en cada tick: arranca bloques cortos que no llegaron al pre-búfer."""
        if self._timer is None and self._first_ms is not None and self._pos < len(self._queue):
            if ticks_diff(now_ms, self._first_ms) >= self.START_AFTER_MS:
                self._start()

    def _start(self):
        if self._timer is not None or not IS_MICROPYTHON:
            return
        import machine  # type: ignore

        self.pwm.set_freq(self.carrier_hz)
        self._starved = 0
        self._timer = machine.Timer(
            freq=self._rate, mode=machine.Timer.PERIODIC, callback=self._on_sample
        )

    def _on_sample(self, _timer):
        """Callback periódico: escribe la siguiente muestra; si no hay, mantiene silencio."""
        q = self._queue
        if self._pos < len(q):
            v = q[self._pos] << 8
            self._pos += 1
            self._starved = 0
        else:
            v = self.MID_DUTY
            self._starved += 1
            if self._starved >= self.IDLE_STOP_SAMPLES:
                self.stop()
                return
        if self._raw is not None:
            self._raw.duty_u16(v)
        else:
            self.pwm.set_duty_u16(v)

    def stop(self):
        """Detiene el temporizador de intercomunicador, limpia la cola y silencia el PWM."""
        if self._timer is not None:
            self._timer.deinit()
            self._timer = None
        self._queue = bytearray()
        self._pos = 0
        self._first_ms = None
        self._starved = 0
        self.pwm.set_duty_u16(0)

class CentralNode(DeviceNode):
    """Nodo de la Unidad Central: clima, luz nocturna, LED RGB, botón táctil y audio."""

    device_type = "central"
    tick_interval_ms = 50

    def __init__(self, buffer=None, clock=None):
        """Configura pines/actuadores según `CENTRAL_PINS` e inicializa el estado local."""
        DeviceNode.__init__(self, buffer, clock)
        self._init_hardware()
        self._init_state()
        self.set_led("green")

    def _init_hardware(self):
        """Instancia adaptadores HAL de sensores y actuadores de la Unidad Central."""
        pins = CENTRAL_PINS
        self.env_sensor = TemperatureHumiditySensorAdapter(
            pins["ENV_SENSOR"], pins["I2C_ID"], pins["I2C_SDA"], pins["I2C_SCL"], pins["DHT_FALLBACK"]
        )
        self.lamp_pwm = PwmOutputAdapter(pins["LAMP_PWM"], max(1000, pins["LAMP_PWM_HZ"]))
        self.audio_pwm = PwmOutputAdapter(pins["AUDIO_PWM"], pins["AUDIO_CARRIER_HZ"])
        self.touch_pin = DigitalPinAdapter(pins["TOUCH_TTP223"], is_output=False)
        self.rgb = (
            DigitalPinAdapter(pins["RGB_RED"]),
            DigitalPinAdapter(pins["RGB_GREEN"]),
            DigitalPinAdapter(pins["RGB_BLUE"]),
        )
        self.intercom = IntercomAudioPlayer(self.audio_pwm, pins["AUDIO_CARRIER_HZ"])

    def _init_state(self):
        """Inicializa umbrales, estado de rampa, reproductor de canciones y acumuladores."""
        self.temp_min, self.temp_max = 18.0, 26.0
        self.hum_min, self.hum_max = 40.0, 60.0
        self.mode = "monitoreo"
        self.led_color = "green"
        self.alarm_active = False

        # Rampa de la luz nocturna
        self.lamp_level = 0.0
        self._ramp_from = 0.0
        self._ramp_to = 0.0
        self._ramp_start_ms = 0
        self._ramp_ms = 0

        # Secuenciador de canciones de cuna
        self.song_notes = []
        self.song_code = None
        self._song_idx = 0
        self._note_start_ms = 0
        self._song_end_ms = None

        # Alarma local y monitoreo ambiental/táctil
        self._alarm_idx = 0
        self._alarm_tone_ms = 0
        self._out_of_range_since = None
        self._env_alerted = False
        self._last_env_ms = None
        self._minute_start_ms = None
        self._temps = []
        self._hums = []
        self._last_touch = 0
        self._last_touch_ms = None

    # ---------- actuadores ----------
    def set_led(self, color):
        """Actualiza el color del LED RGB; devuelve False si el color no existe."""
        bits = RGB_MAP.get(color)
        if bits is None:
            return False
        self.led_color = color
        for pin, bit in zip(self.rgb, bits):
            pin.write(bit)
        return True

    def start_lamp_ramp(self, target_level, ramp_ms, now_ms):
        """Inicia una transición lineal no bloqueante hacia `target_level` (0..100 %)."""
        self._ramp_from = self.lamp_level
        self._ramp_to = float(max(0, min(100, target_level)))
        self._ramp_start_ms = now_ms
        self._ramp_ms = max(0, int(ramp_ms))
        if self._ramp_ms == 0:
            self._apply_lamp(self._ramp_to)

    def _apply_lamp(self, level):
        """Aplica el nivel porcentual inmediato al PWM de la luz nocturna."""
        self.lamp_level = level
        self.lamp_pwm.set_duty_u16(int(level * 65535 / 100))

    def _update_lamp(self, now_ms):
        """Avanza la interpolación lineal de la rampa de luz en cada tick."""
        if self.lamp_level == self._ramp_to:
            return
        elapsed = ticks_diff(now_ms, self._ramp_start_ms)
        if elapsed >= self._ramp_ms:
            self._apply_lamp(self._ramp_to)
            return
        frac = elapsed / self._ramp_ms
        self._apply_lamp(self._ramp_from + (self._ramp_to - self._ramp_from) * frac)

    def _tone(self, freq_hz, duty):
        """Configura frecuencia y ciclo de trabajo en el canal PWM de audio."""
        self.audio_pwm.set_freq(freq_hz)
        self.audio_pwm.set_duty_u16(duty)

    def _update_alarm_audio(self, now_ms):
        """Alterna los dos tonos de alarma local de forma no bloqueante."""
        freq, dur = ALARM_TONES[self._alarm_idx]
        if ticks_diff(now_ms, self._alarm_tone_ms) >= dur:
            self._alarm_idx = (self._alarm_idx + 1) % len(ALARM_TONES)
            self._alarm_tone_ms = now_ms
            freq = ALARM_TONES[self._alarm_idx][0]
        self._tone(freq, MAX_TONE_DUTY)

    def _update_song_audio(self, now_ms):
        """Avanza la melodía nota por nota respetando la duración total si fue indicada."""
        if self._song_end_ms is not None and ticks_diff(now_ms, self._song_end_ms) >= 0:
            self.stop_song()
            return
        note = self.song_notes[self._song_idx]
        if ticks_diff(now_ms, self._note_start_ms) >= note[1]:
            self._song_idx += 1
            if self._song_idx >= len(self.song_notes):
                if self._song_end_ms is None:  # sin duración: una sola reproducción
                    self.stop_song()
                    return
                self._song_idx = 0
            self._note_start_ms = now_ms
            note = self.song_notes[self._song_idx]
        self._tone(note[0], MAX_TONE_DUTY if note[0] > 0 else 0)

    def _update_audio(self, now_ms):
        """Arbitra el canal de audio único: alarma > intercomunicador > canción."""
        self.intercom.service(now_ms)
        if self.alarm_active:
            self._update_alarm_audio(now_ms)
            return
        if self.intercom.active or not self.song_notes:
            return
        self._update_song_audio(now_ms)

    def stop_song(self):
        """Detiene la canción activa y deja el PWM de audio en silencio."""
        self.song_notes = []
        self.song_code = None
        self.audio_pwm.set_duty_u16(0)

    # ---------- sensores ----------
    def _resolve_env_cause(self, temp, hum):
        """Clasifica la causa de desvío ambiental según prioridad temperatura/humedad."""
        if temp > self.temp_max:
            return "temp_high"
        if temp < self.temp_min:
            return "temp_low"
        return "hum_high" if hum > self.hum_max else "hum_low"

    def _sample_env(self, now_ms):
        """Lee temperatura/humedad cada 1 s y emite `env_out_of_range` tras 10 s sostenidos."""
        reading = self.env_sensor.read()
        if reading is None:
            return
        temp, hum = reading
        self._temps.append(temp)
        self._hums.append(hum)
        out_of_range = temp < self.temp_min or temp > self.temp_max or hum < self.hum_min or hum > self.hum_max
        if not out_of_range:
            self._out_of_range_since = None
            self._env_alerted = False
            return
        if self._out_of_range_since is None:
            self._out_of_range_since = now_ms
        if not self._env_alerted and ticks_diff(now_ms, self._out_of_range_since) >= ENV_SUSTAIN_MS:
            self._env_alerted = True
            self.emit_event("env_out_of_range", temp_c=temp, hum_pct=hum, cause=self._resolve_env_cause(temp, hum))

    def _flush_minute(self):
        """Encola el promedio por minuto de temperatura y humedad y reinicia acumuladores."""
        if not self._temps:
            return
        self.emit_telemetry({
            "temp_c": round(sum(self._temps) / len(self._temps), 2),
            "hum_pct": round(sum(self._hums) / len(self._hums), 2),
        })
        self._temps = []
        self._hums = []

    def _poll_touch(self, now_ms):
        """Detecta flanco ascendente en el botón táctil TTP223 con antirrebote."""
        value = self.touch_pin.read()
        if value and not self._last_touch:
            if self._last_touch_ms is None or ticks_diff(now_ms, self._last_touch_ms) >= TOUCH_DEBOUNCE_MS:
                self._last_touch_ms = now_ms
                self.emit_event("button_attention")
        self._last_touch = value

    def tick(self, now_ms=None):
        """Ciclo principal de 50 ms: botón táctil, rampa de luz, audio y muestreo ambiental."""
        now_ms = ticks_ms() if now_ms is None else now_ms
        if self._minute_start_ms is None:
            self._minute_start_ms = now_ms
        self._poll_touch(now_ms)
        self._update_lamp(now_ms)
        self._update_audio(now_ms)
        if self._last_env_ms is None or ticks_diff(now_ms, self._last_env_ms) >= 1000:
            self._last_env_ms = now_ms
            self._sample_env(now_ms)
        if ticks_diff(now_ms, self._minute_start_ms) >= 60000:
            self._minute_start_ms = now_ms
            self._flush_minute()

    # ---------- configuración y comandos ----------
    def apply_config(self, config):
        """Actualiza los umbrales ambientales recibidos en `hello_ack` o `thresholds_set`."""
        self.temp_min = float(config.get("temp_min", self.temp_min))
        self.temp_max = float(config.get("temp_max", self.temp_max))
        self.hum_min = float(config.get("hum_min", self.hum_min))
        self.hum_max = float(config.get("hum_max", self.hum_max))

    def _handle_light_set(self, params, now_ms):
        level = int(params.get("level", 50)) if params.get("on") else 0
        if level < 0 or level > 100:
            return False, "level_fuera_de_rango"
        self.start_lamp_ramp(level, int(params.get("ramp_ms", 1500)), now_ms)
        return True, None

    def _handle_status_led(self, params):
        if not self.set_led(str(params.get("color", ""))):
            return False, "color_invalido"
        return True, None

    def _handle_mode_set(self, params):
        mode = str(params.get("mode", ""))
        if mode not in MODE_COLORS:
            return False, "modo_invalido"
        self.mode = mode
        self.set_led(MODE_COLORS[mode])
        return True, None

    def _handle_alarm_set(self, params, now_ms):
        self.alarm_active = bool(params.get("on"))
        if self.alarm_active:
            self.intercom.stop()
            self._alarm_idx = 0
            self._alarm_tone_ms = now_ms
            self._tone(ALARM_TONES[0][0], MAX_TONE_DUTY)
            self.set_led("red")
        else:
            self.audio_pwm.set_duty_u16(0)
            self.set_led(MODE_COLORS.get(self.mode, "green"))
        return True, None

    def _handle_song_play(self, params, now_ms):
        if params.get("action", "play") == "stop":
            self.stop_song()
            return True, None
        notes = []
        # Acepta tanto `freq_hz` (en memoria) como `freq` (esquema Postgres)
        for note in params.get("notes") or []:
            freq = int(note.get("freq_hz", note.get("freq", 0)))
            ms = int(note.get("ms", 0))
            if 0 <= freq <= 5000 and 0 < ms <= 5000:
                notes.append((freq, ms))
        if not notes:
            return False, "sin_notas"
        self.song_notes = notes
        self.song_code = params.get("song")
        self._song_idx = 0
        self._note_start_ms = now_ms
        duration_s = int(params.get("duration_s", 0))
        self._song_end_ms = now_ms + duration_s * 1000 if duration_s > 0 else None
        if not self.alarm_active and not self.intercom.active:
            self._tone(notes[0][0], MAX_TONE_DUTY)
        return True, None

    def _handle_audio_chunk(self, params):
        if self.alarm_active:
            return False, "alarma_activa"
        rate = int(params.get("rate", 8000))
        if rate < 4000 or rate > 16000:
            return False, "rate_invalido"
        pcm = b64decode(str(params.get("pcm_b64", "")))
        if not pcm or len(pcm) > MAX_AUDIO_CHUNK_BYTES:
            return False, "pcm_invalido"
        if not self.intercom.enqueue(pcm, rate):
            return False, "cola_audio_llena"
        return True, None

    def handle_command(self, cmd, params, now_ms=None):
        """Ejecuta un comando del servidor TCP sobre los actuadores de la central."""
        now_ms = ticks_ms() if now_ms is None else now_ms
        if cmd == "light_set":
            return self._handle_light_set(params, now_ms)
        if cmd == "status_led":
            return self._handle_status_led(params)
        if cmd == "mode_set":
            return self._handle_mode_set(params)
        if cmd == "alarm_set":
            return self._handle_alarm_set(params, now_ms)
        if cmd == "thresholds_set":
            self.apply_config(params)
            return True, None
        if cmd == "song_play":
            return self._handle_song_play(params, now_ms)
        if cmd == "audio_chunk":
            return self._handle_audio_chunk(params)
        return False, "unknown_cmd"


if IS_MICROPYTHON:
    import secrets  # type: ignore  # noqa: E402 - solo existe en la Pico, nunca en Git

    run(CentralNode(), secrets)
