#include "all.h"
#include "app/morse.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typeof(gEeprom) gEeprom; static struct G g = {1u << 5}; struct G *GPIOC = &g;
int gCurrentFunction, gScanStateDir, gRequestDisplayScreen; bool gRxVfoIsActive, gUpdateStatus; uint8_t gSerialConfigCountDown_500ms = 12;
static Freq f1 = {43350000}, f2 = {14550000}; static VFO_Info_t v1 = {&f1, 2}, v2 = {&f2, 2}; VFO_Info_t *gTxVfo = &v1, *gRxVfo = &v1;
static unsigned now, on_air, tx_since; static int tone, key_at = -1, uart_at = -1, ptt_at = -1, allow = 1, txpower = -1;
int KEYBOARD_Poll(void) { return key_at >= 0 && (int)now >= key_at ? 13 : KEY_INVALID; }
bool GPIO_CheckBit(uint32_t *d, uint8_t b) { return !(ptt_at >= 0 && (int)now >= ptt_at) && (*d >> b & 1); }
bool UART_IsCommandAvailable(void) { return uart_at >= 0 && (int)now >= uart_at; }
void SYSTEM_DelayMs(uint32_t n) { now += n; if (gCurrentFunction == FUNCTION_TRANSMIT) on_air += n; }
static void set(int t) { if (t != tone) { printf("%s%u", t ? " +" : " -", now); tone = t; } }
void BK4819_EnterTxMute(void) { set(0); } void BK4819_ExitTxMute(void) { set(1); }
void BK4819_WriteRegister(int r, uint16_t v) { (void)r; (void)v; } void BK4819_SetAF(int a) { (void)a; } void BK4819_EnableTXLink(void) {}
void FUNCTION_Select(int f) { gCurrentFunction = f; } void RADIO_SetupRegisters(bool b) { (void)b; }
void RADIO_ConfigureSquelchAndOutputPower(VFO_Info_t *v) { txpower = v->OUTPUT_POWER; }
void RADIO_PrepareTX(void) { if (allow && !gSerialConfigCountDown_500ms) { gCurrentFunction = FUNCTION_TRANSMIT; tx_since = now; printf(" power%d", txpower); } }
int main(int n, char **a) {   // text seconds wpm frequency [name=value...]
	strncpy(gMorseRequest.Text, a[1], MORSE_TEXT_SIZE); gMorseRequest.Seconds = atoi(a[2]); gMorseRequest.Wpm = atoi(a[3]); gMorseRequest.Frequency = strtoul(a[4], 0, 10);
	for (int i = 5; i < n; i++) { char *v = strchr(a[i], '='); int x = atoi(v + 1); *v = 0;
		if (!strcmp(a[i], "key")) key_at = x; if (!strcmp(a[i], "uart")) uart_at = x; if (!strcmp(a[i], "ptt")) ptt_at = x; if (!strcmp(a[i], "allow")) allow = x;
		if (!strcmp(a[i], "scan")) gScanStateDir = x; if (!strcmp(a[i], "power")) gMorseRequest.Power = x; if (!strcmp(a[i], "dw")) { gEeprom.DUAL_WATCH = 1; gRxVfo = &v2; gRxVfoIsActive = x; } }
	uint16_t ms; int r = MORSE_Transmit(&ms);
	printf("\nresult=%d ms=%u onair=%u transmitting=%d tone=%d power=%d\n", r, ms, on_air, gCurrentFunction, tone, v1.OUTPUT_POWER); return 0; }
