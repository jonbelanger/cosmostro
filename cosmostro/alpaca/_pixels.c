/* FITS pixels to Alpaca pixels in one pass: native byte order, unsigned, [x][y][plane].
 * Built by install.sh; images.py does the same, more slowly, when it is absent. */
#include <stddef.h>
#include <stdint.h>

#define TILE 64 /* both sides of a tile stay in the cache while it is turned */

void cosmostro_turn16(const uint8_t *src, uint16_t *dst, int w, int h, int planes,
                      int flip, int swap, uint16_t flipbit)
{
    for (int p = 0; p < planes; p++) {
        const uint8_t *plane = src + (size_t)p * w * h * 2;
        for (int x0 = 0; x0 < w; x0 += TILE)
            for (int y0 = 0; y0 < h; y0 += TILE)
                for (int x = x0; x < w && x < x0 + TILE; x++)
                    for (int y = y0; y < h && y < y0 + TILE; y++) {
                        uint16_t v;
                        __builtin_memcpy(&v, plane + ((size_t)(flip ? h - 1 - y : y) * w + x) * 2, 2);
                        if (swap)
                            v = __builtin_bswap16(v);
                        dst[((size_t)x * h + y) * planes + p] = v ^ flipbit;
                    }
    }
}

void cosmostro_turn8(const uint8_t *src, uint8_t *dst, int w, int h, int planes, int flip)
{
    for (int p = 0; p < planes; p++) {
        const uint8_t *plane = src + (size_t)p * w * h;
        for (int x0 = 0; x0 < w; x0 += TILE)
            for (int y0 = 0; y0 < h; y0 += TILE)
                for (int x = x0; x < w && x < x0 + TILE; x++)
                    for (int y = y0; y < h && y < y0 + TILE; y++)
                        dst[((size_t)x * h + y) * planes + p] = plane[(size_t)(flip ? h - 1 - y : y) * w + x];
    }
}
