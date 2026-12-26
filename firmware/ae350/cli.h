/*
 * cli.h - Non-blocking UART1 interactive command-line interface
 *
 * Commands:
 *   help
 *   status
 *   logits
 *   crc
 *   mode live|norm|abn|crit
 *   reset
 */

#ifndef CLI_H
#define CLI_H

#include <stdint.h>
#include "app.h"

void cli_init(cli_state_t *cli, uint32_t uart_base);
void cli_feed_char(cli_state_t *cli, fw_context_t *ctx, uint8_t ch);
void cli_poll(cli_state_t *cli, fw_context_t *ctx);

#endif /* CLI_H */
