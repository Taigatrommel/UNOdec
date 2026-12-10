#include <Wire.h>
#include <Adafruit_PWMServoDriver.h>
#include <NmraDcc.h>
#include <EEPROM.h>
#include <string.h>

// UNOdec v0.9.5 - 16-channel PCA9685 DCC servo decoder
// EEPROM settings relocated above the NmraDcc CV storage area.

#define DCC_PIN 2
#define CHANNEL_COUNT 16

Adafruit_PWMServoDriver pwm = Adafruit_PWMServoDriver(0x40);
NmraDcc Dcc;

const uint16_t MIN_DCC_ADDRESS = 1;
const uint16_t MAX_DCC_ADDRESS = 2044;
const int MIN_PULSE = 250;
const int MAX_PULSE = 500;
const int STEP_SIZE = 2;
const int MIN_SPEED = 10;
const int MAX_SPEED = 500;
const int SPEED_STEP = 10;

const byte RELEASE_ALWAYS_ON = 0;
const byte RELEASE_IMMEDIATE = 1;
const byte RELEASE_TIMED = 2;

const uint16_t EEPROM_MAGIC_V06 = 0x5536;
const uint16_t EEPROM_MAGIC_V08 = 0x5538;
const uint16_t EEPROM_MAGIC_V093 = 0x553A;

struct ChannelConfig {
  uint16_t address;
  int16_t position0;
  int16_t position1;
  uint16_t speed;
  byte releaseMode;
  uint16_t releaseDelay;
};

struct CalibrationDataV06 {
  uint16_t magic;
  int16_t position0;
  int16_t position1;
  uint16_t speed;
  byte releaseMode;
  uint16_t releaseDelay;
};

struct ChannelState {
  int currentPulse;
  int targetPulse;
  bool servoMoving;
  bool releasePending;
  unsigned long lastStepTime;
  unsigned long releaseStartTime;
};

ChannelConfig config[CHANNEL_COUNT];
ChannelState state[CHANNEL_COUNT];
byte selectedChannel = 0;

char commandBuffer[32];
byte commandLength = 0;

bool validPulse(int value) {
  return value >= MIN_PULSE && value <= MAX_PULSE;
}

bool validConfig(const ChannelConfig &c) {
  return c.address >= MIN_DCC_ADDRESS &&
         c.address <= MAX_DCC_ADDRESS &&
         validPulse(c.position0) &&
         validPulse(c.position1) &&
         c.speed >= MIN_SPEED &&
         c.speed <= MAX_SPEED &&
         c.releaseMode <= RELEASE_TIMED &&
         c.releaseDelay <= 5000;
}

void setDefaultConfig(byte ch) {
  config[ch].address = 1 + ch;
  config[ch].position0 = 375;
  config[ch].position1 = 400;
  config[ch].speed = 100;
  config[ch].releaseMode = RELEASE_TIMED;
  config[ch].releaseDelay = 1000;
}

void initialiseRuntimeState(byte ch) {
  state[ch].currentPulse = config[ch].position0;
  state[ch].targetPulse = config[ch].position0;
  state[ch].servoMoving = false;
  state[ch].releasePending = false;
  state[ch].lastStepTime = millis();
  state[ch].releaseStartTime = 0;
}

// v0.9.4 EEPROM storage.
// Use the EEPROM.get()/put() approach from v0.5/v0.6, with a new magic
// value and one-channel-at-a-time transfers to limit SRAM stack usage.
const uint16_t EEPROM_MAGIC_V095 = 0x553C;
// NmraDcc stores CVs at EEPROM address CV (CV7, CV8, etc.).
// Reserve EEPROM addresses 0-255 for DCC CVs and start UNOdec data at 256.
const int EEPROM_SETTINGS_BASE = 256;
const int EEPROM_CHANNELS_OFFSET = EEPROM_SETTINGS_BASE + sizeof(uint16_t);

// Compare the actual configuration fields. Do not compare struct padding bytes:
// AVR may leave padding bytes unspecified.
bool sameConfig(const ChannelConfig &a, const ChannelConfig &b) {
  return a.address == b.address &&
         a.position0 == b.position0 &&
         a.position1 == b.position1 &&
         a.speed == b.speed &&
         a.releaseMode == b.releaseMode &&
         a.releaseDelay == b.releaseDelay;
}

// Diagnostic: show channel 0 exactly as it exists in EEPROM immediately
// after a save, so we can distinguish a write problem from a reset/read problem.
void printChannel0EEPROM(const __FlashStringHelper *label) {
  const int address = EEPROM_CHANNELS_OFFSET;
  ChannelConfig stored;
  EEPROM.get(address, stored);

  Serial.println(label);
  Serial.print(F("Decoded channel 0: address=")); Serial.print(stored.address);
  Serial.print(F(" position0=")); Serial.print(stored.position0);
  Serial.print(F(" position1=")); Serial.print(stored.position1);
  Serial.print(F(" speed=")); Serial.print(stored.speed);
  Serial.print(F(" releaseMode=")); Serial.print(stored.releaseMode);
  Serial.print(F(" releaseDelay=")); Serial.println(stored.releaseDelay);

  Serial.print(F("Raw EEPROM bytes at settings channel 0 address 258: "));
  for (byte i = 0; i < sizeof(ChannelConfig); i++) {
    byte b = EEPROM.read(address + i);
    if (b < 16) Serial.print('0');
    Serial.print(b, HEX);
    Serial.print(' ');
  }
  Serial.println();
}

// Settings are stored from EEPROM address 256 onward. NmraDcc uses EEPROM
// addresses matching CV numbers, so its CV7 and CV8 writes previously
// overwrote bytes inside channel 0 when our settings started at address 0.
void saveSettings() {
  const uint16_t invalidMagic = 0;
  EEPROM.put(EEPROM_SETTINGS_BASE, invalidMagic);

  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    const int address = EEPROM_CHANNELS_OFFSET +
                        (int)ch * (int)sizeof(ChannelConfig);
    EEPROM.put(address, config[ch]);

    ChannelConfig check;
    EEPROM.get(address, check);
    if (!validConfig(check) || !sameConfig(check, config[ch])) {
      Serial.print(F("EEPROM SAVE FAILED: channel readback mismatch at "));
      Serial.println(ch);
      return;
    }
  }

  EEPROM.put(EEPROM_SETTINGS_BASE, EEPROM_MAGIC_V095);
  uint16_t magicCheck = 0;
  EEPROM.get(EEPROM_SETTINGS_BASE, magicCheck);
  if (magicCheck != EEPROM_MAGIC_V095) {
    Serial.println(F("EEPROM SAVE FAILED: final magic readback mismatch."));
    return;
  }

  Serial.println(F("All 16 channel settings saved and read back successfully."));
  printChannel0EEPROM(F("EEPROM immediately after save:"));
}

bool loadCurrentSettings() {
  uint16_t magic = 0;
  EEPROM.get(EEPROM_SETTINGS_BASE, magic);
  if (magic != EEPROM_MAGIC_V095) return false;

  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    const int address = EEPROM_CHANNELS_OFFSET +
                        (int)ch * (int)sizeof(ChannelConfig);
    ChannelConfig stored;
    EEPROM.get(address, stored);
    if (!validConfig(stored)) {
      Serial.print(F("EEPROM v0.9.5 validation failed at channel "));
      Serial.println(ch);
      Serial.print(F("Record address: "));
      Serial.print(address);
      Serial.print(F(" | sizeof(ChannelConfig): "));
      Serial.println(sizeof(ChannelConfig));
      return false;
    }
    config[ch] = stored;
  }

  Serial.println(F("UNOdec v0.9.5 settings loaded and validated."));
  return true;
}

// Recover older multi-channel settings where possible. Earlier versions
// stored their magic at address 0 and channels from address 2. NmraDcc's
// CV7/CV8 bytes may have damaged channel 0, so an invalid channel is defaulted
// individually rather than discarding all the other channel settings.
bool migrateOldLayout(uint16_t oldMagic, const __FlashStringHelper *version) {
  uint16_t storedMagic = 0;
  EEPROM.get(0, storedMagic);
  if (storedMagic != oldMagic) return false;

  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    const int oldAddress = (int)sizeof(uint16_t) +
                           (int)ch * (int)sizeof(ChannelConfig);
    ChannelConfig oldConfig;
    EEPROM.get(oldAddress, oldConfig);
    if (validConfig(oldConfig)) config[ch] = oldConfig;
    else setDefaultConfig(ch);
  }

  Serial.print(F("Migrating older "));
  Serial.print(version);
  Serial.println(F(" settings to the protected EEPROM area."));
  saveSettings();
  return true;
}

void loadSettings() {
  if (loadCurrentSettings()) return;

  // v0.9.4, v0.9.3 and v0.8 used the same channel-record layout at address 2.
  if (migrateOldLayout(0x553B, F("v0.9.4"))) return;
  if (migrateOldLayout(EEPROM_MAGIC_V093, F("v0.9.3"))) return;
  if (migrateOldLayout(EEPROM_MAGIC_V08, F("v0.8"))) return;

  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) setDefaultConfig(ch);
  Serial.println(F("No valid saved settings; loading factory defaults (addresses 1-16)."));
  saveSettings();
}

void enableServoOutput(byte ch) {
  pwm.setPWM(ch, 0, state[ch].currentPulse);
}

void disableServoOutput(byte ch) {
  pwm.setPWM(ch, 0, 4096);
}

void finishMovement(byte ch) {
  state[ch].servoMoving = false;

  if (config[ch].releaseMode == RELEASE_ALWAYS_ON) {
    state[ch].releasePending = false;
    enableServoOutput(ch);
  }
  else if (config[ch].releaseMode == RELEASE_IMMEDIATE) {
    state[ch].releasePending = false;
    disableServoOutput(ch);
  }
  else {
    state[ch].releasePending = true;
    state[ch].releaseStartTime = millis();
  }
}

void moveTo(byte ch, int newTarget) {
  newTarget = constrain(newTarget, MIN_PULSE, MAX_PULSE);

  if (newTarget == state[ch].targetPulse && state[ch].servoMoving) {
    return;
  }

  state[ch].targetPulse = newTarget;
  enableServoOutput(ch);
  state[ch].releasePending = false;

  if (state[ch].currentPulse == state[ch].targetPulse) {
    finishMovement(ch);
  }
  else {
    state[ch].servoMoving = true;
    state[ch].lastStepTime = millis();
  }
}

void updateServos() {
  unsigned long now = millis();

  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    if (state[ch].servoMoving) {
      unsigned long interval = 1000UL / config[ch].speed;

      if (now - state[ch].lastStepTime >= interval) {
        state[ch].lastStepTime = now;

        if (state[ch].currentPulse < state[ch].targetPulse) {
          state[ch].currentPulse++;
        }
        else if (state[ch].currentPulse > state[ch].targetPulse) {
          state[ch].currentPulse--;
        }

        pwm.setPWM(ch, 0, state[ch].currentPulse);

        if (state[ch].currentPulse == state[ch].targetPulse) {
          finishMovement(ch);
        }
      }
    }

    if (state[ch].releasePending && !state[ch].servoMoving) {
      if (now - state[ch].releaseStartTime >= config[ch].releaseDelay) {
        state[ch].releasePending = false;
        disableServoOutput(ch);
      }
    }
  }
}

// Keep the exact DCC callback signature used by the working v0.6.
void notifyDccAccTurnoutOutput(uint16_t Addr, uint8_t Direction, uint8_t OutputPower) {
  if (OutputPower == 0) return;

  bool matched = false;
  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    if (config[ch].address == Addr) {
      matched = true;
      if (Direction == 0) {
        moveTo(ch, config[ch].position0);
      } else {
        moveTo(ch, config[ch].position1);
      }
    }
  }

  if (matched) {
    Serial.print(F("DCC address: "));
    Serial.print(Addr);
    Serial.print(F(" | Direction: "));
    Serial.print(Direction);
    Serial.print(F(" | Channel(s):"));
    for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
      if (config[ch].address == Addr) {
        Serial.print(' ');
        Serial.print(ch);
      }
    }
    Serial.println();
  }
}

void showSettings(byte ch) {
  Serial.println();
  Serial.print(F("------ UNOdec v0.9.5 | Channel "));
  Serial.print(ch);
  Serial.println(F(" ------"));
  Serial.print(F("DCC address: ")); Serial.println(config[ch].address);
  Serial.print(F("Position 0: ")); Serial.println(config[ch].position0);
  Serial.print(F("Position 1: ")); Serial.println(config[ch].position1);
  Serial.print(F("Movement speed: "));
  Serial.print(config[ch].speed);
  Serial.println(F(" counts/second"));
  Serial.print(F("Release mode: "));
  if (config[ch].releaseMode == RELEASE_ALWAYS_ON) Serial.println(F("0 - Always on"));
  else if (config[ch].releaseMode == RELEASE_IMMEDIATE) Serial.println(F("1 - Immediate release"));
  else Serial.println(F("2 - Timed release"));
  Serial.print(F("Release delay: "));
  Serial.print(config[ch].releaseDelay);
  Serial.println(F(" ms"));
  Serial.print(F("Current pulse: ")); Serial.println(state[ch].currentPulse);
  Serial.print(F("Target pulse: ")); Serial.println(state[ch].targetPulse);
  Serial.println(F("--------------------------------"));
}

void listAllChannels() {
  Serial.println();
  Serial.println(F("Ch | DCC address | Pos 0 | Pos 1 | Speed | Release | Delay"));
  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    Serial.print(ch); Serial.print(F("  | "));
    Serial.print(config[ch].address); Serial.print(F("          | "));
    Serial.print(config[ch].position0); Serial.print(F("   | "));
    Serial.print(config[ch].position1); Serial.print(F("   | "));
    Serial.print(config[ch].speed); Serial.print(F("   | "));
    Serial.print(config[ch].releaseMode); Serial.print(F("       | "));
    Serial.println(config[ch].releaseDelay);
  }
}

void showHelp() {
  Serial.println();
  Serial.println(F("UNOdec v0.9.5 commands"));
  Serial.println(F("C=x      Select channel 0 to 15"));
  Serial.println(F("A=xxx    Set selected channel DCC address (1-2044)"));
  Serial.println(F("0+ / 0-  Adjust position 0"));
  Serial.println(F("1+ / 1-  Adjust position 1"));
  Serial.println(F("0=xxx    Set position 0 directly"));
  Serial.println(F("1=xxx    Set position 1 directly"));
  Serial.println(F("V=xxx    Set movement speed"));
  Serial.println(F("V+ / V-  Adjust movement speed"));
  Serial.println(F("R=0      Always on"));
  Serial.println(F("R=1      Immediate release"));
  Serial.println(F("R=2      Timed release"));
  Serial.println(F("T=xxx    Set release delay in ms"));
  Serial.println(F("S        Save all settings to EEPROM"));
  Serial.println(F("?        Show selected channel settings and help"));
  Serial.println(F("L        List all 16 channels"));
  Serial.println(F("Pulse limits 250-500; speed 10-500; delay 0-5000 ms"));
  Serial.println();
}

void processCommand(char *cmd) {
  int value;

  if (strcmp(cmd, "?") == 0) {
    showSettings(selectedChannel);
    showHelp();
    return;
  }
  if (strcmp(cmd, "L") == 0 || strcmp(cmd, "l") == 0) {
    listAllChannels();
    return;
  }
  if (strcmp(cmd, "S") == 0 || strcmp(cmd, "s") == 0) {
    saveSettings();
    return;
  }

  if (sscanf(cmd, "C=%d", &value) == 1) {
    if (value >= 0 && value < CHANNEL_COUNT) {
      selectedChannel = value;
      Serial.print(F("Selected channel "));
      Serial.println(selectedChannel);
      showSettings(selectedChannel);
    } else {
      Serial.println(F("Channel must be between 0 and 15."));
    }
    return;
  }

  if (sscanf(cmd, "A=%d", &value) == 1) {
    if (value >= MIN_DCC_ADDRESS && value <= MAX_DCC_ADDRESS) {
      config[selectedChannel].address = value;
      Serial.print(F("Channel "));
      Serial.print(selectedChannel);
      Serial.print(F(" assigned DCC address "));
      Serial.println(config[selectedChannel].address);
      showSettings(selectedChannel);
    } else {
      Serial.println(F("DCC address must be between 1 and 2044."));
    }
    return;
  }

  if (strcmp(cmd, "0+") == 0) {
    config[selectedChannel].position0 =
      constrain(config[selectedChannel].position0 + STEP_SIZE, MIN_PULSE, MAX_PULSE);
    moveTo(selectedChannel, config[selectedChannel].position0);
  }
  else if (strcmp(cmd, "0-") == 0) {
    config[selectedChannel].position0 =
      constrain(config[selectedChannel].position0 - STEP_SIZE, MIN_PULSE, MAX_PULSE);
    moveTo(selectedChannel, config[selectedChannel].position0);
  }
  else if (strcmp(cmd, "1+") == 0) {
    config[selectedChannel].position1 =
      constrain(config[selectedChannel].position1 + STEP_SIZE, MIN_PULSE, MAX_PULSE);
    moveTo(selectedChannel, config[selectedChannel].position1);
  }
  else if (strcmp(cmd, "1-") == 0) {
    config[selectedChannel].position1 =
      constrain(config[selectedChannel].position1 - STEP_SIZE, MIN_PULSE, MAX_PULSE);
    moveTo(selectedChannel, config[selectedChannel].position1);
  }
  else if (sscanf(cmd, "0=%d", &value) == 1) {
    if (validPulse(value)) {
      config[selectedChannel].position0 = value;
      moveTo(selectedChannel, value);
    } else Serial.println(F("Position must be between 250 and 500."));
  }
  else if (sscanf(cmd, "1=%d", &value) == 1) {
    if (validPulse(value)) {
      config[selectedChannel].position1 = value;
      moveTo(selectedChannel, value);
    } else Serial.println(F("Position must be between 250 and 500."));
  }
  else if (sscanf(cmd, "V=%d", &value) == 1) {
    config[selectedChannel].speed = constrain(value, MIN_SPEED, MAX_SPEED);
  }
  else if (strcmp(cmd, "V+") == 0) {
    config[selectedChannel].speed =
      min((int)config[selectedChannel].speed + SPEED_STEP, MAX_SPEED);
  }
  else if (strcmp(cmd, "V-") == 0) {
    config[selectedChannel].speed =
      max((int)config[selectedChannel].speed - SPEED_STEP, MIN_SPEED);
  }
  else if (sscanf(cmd, "R=%d", &value) == 1) {
    if (value >= RELEASE_ALWAYS_ON && value <= RELEASE_TIMED) {
      config[selectedChannel].releaseMode = value;
      if (!state[selectedChannel].servoMoving) {
        if (value == RELEASE_ALWAYS_ON) {
          state[selectedChannel].releasePending = false;
          enableServoOutput(selectedChannel);
        } else if (value == RELEASE_IMMEDIATE) {
          state[selectedChannel].releasePending = false;
          disableServoOutput(selectedChannel);
        } else {
          enableServoOutput(selectedChannel);
          state[selectedChannel].releasePending = true;
          state[selectedChannel].releaseStartTime = millis();
        }
      }
    } else Serial.println(F("Release mode must be 0, 1 or 2."));
  }
  else if (sscanf(cmd, "T=%d", &value) == 1) {
    if (value >= 0 && value <= 5000) {
      config[selectedChannel].releaseDelay = value;
      if (config[selectedChannel].releaseMode == RELEASE_TIMED &&
          state[selectedChannel].releasePending) {
        state[selectedChannel].releaseStartTime = millis();
      }
    } else Serial.println(F("Delay must be between 0 and 5000 ms."));
  }
  else {
    Serial.println(F("Unknown command. Enter ? for help."));
    return;
  }

  showSettings(selectedChannel);
}

void readSerialCommands() {
  while (Serial.available()) {
    char incoming = Serial.read();
    if (incoming == '\n' || incoming == '\r') {
      if (commandLength > 0) {
        commandBuffer[commandLength] = '\0';
        processCommand(commandBuffer);
        commandLength = 0;
      }
    } else if (commandLength < sizeof(commandBuffer) - 1) {
      commandBuffer[commandLength++] = incoming;
    }
  }
}

void setup() {
  Serial.begin(115200);
  Serial.println();
  Serial.println(F("UNOdec v0.9.5 starting..."));

  pwm.begin();
  pwm.setPWMFreq(50);

  // Preserve the exact working DCC initialisation from v0.6.
  Dcc.pin(DCC_PIN, 0);
  Dcc.init(
    MAN_ID_DIY,
    10,
    CV29_ACCESSORY_DECODER | CV29_OUTPUT_ADDRESS_MODE,
    0
  );

  loadSettings();

  for (byte ch = 0; ch < CHANNEL_COUNT; ch++) {
    initialiseRuntimeState(ch);
    pwm.setPWM(ch, 0, state[ch].currentPulse);

    if (config[ch].releaseMode == RELEASE_ALWAYS_ON) {
      state[ch].releasePending = false;
    } else if (config[ch].releaseMode == RELEASE_IMMEDIATE) {
      disableServoOutput(ch);
    } else {
      state[ch].releasePending = true;
      state[ch].releaseStartTime = millis();
    }
  }

  Serial.println(F("UNOdec v0.9.5 ready."));
  Serial.println(F("Factory default DCC addresses are 1 to 16 unless changed."));
  showSettings(selectedChannel);
  showHelp();
}

void loop() {
  Dcc.process();
  readSerialCommands();
  updateServos();
}
