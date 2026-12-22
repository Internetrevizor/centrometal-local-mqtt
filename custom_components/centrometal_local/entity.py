"""What the entities of this integration share."""

from homeassistant.core import callback


class WritesOnChange:
    """Writes the state only when what Home Assistant shows changed.

    The stream from the app brings several updates every read, and each one would otherwise be a state write of every
    entity, with nothing changed. The sensors of the boiler's readings have their own rule (sensor.PelTecValue).
    """

    _shown = None

    @callback
    def _handle_coordinator_update(self):
        shown = (self.available, self.state, self.extra_state_attributes)
        if shown != self._shown:
            self._shown = shown
            self.async_write_ha_state()
