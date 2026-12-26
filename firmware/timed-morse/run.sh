#!/bin/sh
# usage: run.sh FIRMWARE_SOURCE   compiles app/morse.c with a simulated radio and checks what it transmits
set -e
here=$(cd "$(dirname "$0")" && pwd)
source=$(cd "$1" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp "$here/sim.c" "$here/check.py" "$work"
for header in app/app app/chFrScanner app/uart bsp/dp32g030/gpio driver/bk4819 driver/gpio driver/keyboard \
        driver/system functions misc radio settings ui/ui; do
    mkdir -p "$work/stub/$(dirname $header)"
    echo '#include "all.h"' > "$work/stub/$header.h"
done
cp "$here/stub/all.h" "$work/stub/"
cp "$source/app/morse.h" "$work/stub/app/"
cd "$work"
gcc -std=gnu2x -w -Istub -o sim sim.c "$source/app/morse.c"
python3 -I check.py
