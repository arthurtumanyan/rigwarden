#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
typedef struct { uint32_t Frequency; } Freq; typedef struct { Freq *pTX; uint8_t OUTPUT_POWER; } VFO_Info_t;
enum { FUNCTION_FOREGROUND, FUNCTION_TRANSMIT }; enum { SCAN_OFF }; enum { DUAL_WATCH_OFF, DW_ON }; enum { CROSS_BAND_OFF, XB_ON };
enum { OUTPUT_POWER_LOW, OUTPUT_POWER_MID, OUTPUT_POWER_HIGH }; enum { KEY_INVALID = 19 }; enum { GPIOC_PIN_PTT = 5 }; enum { DISPLAY_MAIN };
enum { BK4819_REG_70 = 0x70, BK4819_REG_71 = 0x71 }; enum { BK4819_AF_MUTE };
#define BK4819_REG_70_ENABLE_TONE1 (1u << 15)
#define BK4819_REG_70_SHIFT_TONE1_TUNING_GAIN 8
struct { uint8_t DUAL_WATCH, CROSS_BAND_RX_TX; } extern gEeprom; struct G { uint32_t DATA; } extern *GPIOC;
extern int gCurrentFunction, gScanStateDir, gRequestDisplayScreen; extern bool gRxVfoIsActive, gUpdateStatus; extern uint8_t gSerialConfigCountDown_500ms;
extern VFO_Info_t *gTxVfo, *gRxVfo;
int KEYBOARD_Poll(void); bool GPIO_CheckBit(uint32_t *, uint8_t); bool UART_IsCommandAvailable(void); void SYSTEM_DelayMs(uint32_t);
void BK4819_EnterTxMute(void); void BK4819_ExitTxMute(void); void BK4819_WriteRegister(int, uint16_t); void BK4819_SetAF(int); void BK4819_EnableTXLink(void);
void FUNCTION_Select(int); void RADIO_PrepareTX(void); void RADIO_ConfigureSquelchAndOutputPower(VFO_Info_t *); void RADIO_SetupRegisters(bool);
