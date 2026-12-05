## Hardware pinning

ESP32 Pins           <->        peripherals

    Sensor MUX
        pin04                   MUX in/out
        pin05                   MUX S0
        pin18                   MUX S1
        pin19                   MUX S2
        pin23                   MUX S3
        pin02                   MUX enable

        pin33                   switch [GND/3v3, via pull-up/down] (for labeling or other functions)

    on board1 direct wired, without resistor (take care!)
        pin32                   RGB-blue
        pin35                   RGB-green
        pin34                   RGB-red

    on-board & off-board via pin header
        pin25                   buzzer1-THT-top
        pin26                   buzzer2-SMD-bottom

    for IMU, RTC, (1x free slot)
        pin21                   I2C-SDA
        pin22                   I2C-SCL
        pin15                   I2C-enable/reset    // mb. not required

    for microSD card
        pin12                   SPI-MISO
        pin13                   SPI-MOSI
        pin14                   SPI-CLK
        pin27                   SPI-CS/SS

        rest                    unsused

