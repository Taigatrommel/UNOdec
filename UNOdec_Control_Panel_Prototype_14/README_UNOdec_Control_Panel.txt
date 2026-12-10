UNOdec Control Panel — Prototype 13

Windows desktop GUI for UNOdec v0.9.5.

Changes in Prototype 13:
- Retains the Prototype 12 dark-mode layout and DIN 1451 font preference.
- Tightens vertical spacing and reduces the activity-log height so the full
  channel editor, calibration controls and buttons remain accessible in a
  typical 1268 x 784 desktop window.
- Makes the draggable slider thumb orange for better visibility.
- Keeps the numeric position fields beside the sliders; Enter or leaving a
  field applies a valid value (250–500) and updates the servo.
- No Arduino firmware or serial protocol changes.

Requirements:
- Windows 10/11
- Python 3.10 or newer
- pyserial (installed by the included launcher)

Run:
Double-click Run_UNOdec_Control_Panel.bat.

Font:
DIN 1451 is preferred when installed. If unavailable, the application falls
back to Bahnschrift or Arial.

Before connecting, close Arduino Serial Monitor/Plotter if it is using the
same COM port. Servo calibration changes are not permanent until saved to
Arduino EEPROM.
