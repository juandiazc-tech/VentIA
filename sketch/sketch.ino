#include <Arduino_RouterBridge.h>
#include <Arduino_LED_Matrix.h>
#include <vector>
#include <zephyr/kernel.h>

Arduino_LED_Matrix matrix;

K_MUTEX_DEFINE(mtx);

void setup() {
  matrix.begin();
  matrix.setGrayscaleBits(3);
  matrix.clear();

  Bridge.begin();
  Bridge.provide("draw", draw);
}

void loop() {}

void draw(std::vector<uint8_t> frame) {
  if (frame.empty()) return;
  k_mutex_lock(&mtx, K_FOREVER);
  matrix.draw(frame.data());
  k_mutex_unlock(&mtx);
}
