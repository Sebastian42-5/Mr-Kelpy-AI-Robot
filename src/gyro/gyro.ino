#include <Wire.h>
#include <avr/wdt.h>

const int MPU = 0x68;

int16_t raw_ax, raw_ay, raw_az;
int16_t raw_gx, raw_gy, raw_gz;
int16_t temp;

float gx_offset = 0, gy_offset = 0, gz_offset = 0;

float yaw = 0;
float target_yaw = 0;  // the reference point for the yaw will always be zero 
float desired_angle_change = 0;

float TURNING_TOLERANCE = 4.0; // how much the robot can deviate from the target angle before it stops turning
float error = 0; // the difference between the target angle and the current angle

float desired_distance_to_travel = 0; // the distance the robot should travel forward in centimeters


float speed = 15.0; // the speed of the robot in centimeters per second
unsigned long move_start_time = 0; // the time when the robot started moving

enum RobotState {
  IDLE,
  TURNING,
  MOVING_FORWARD,
  MOVING_BACKWARD
};

RobotState robot_state = IDLE;

unsigned long prev_time;
float dt;

unsigned long last_report_time = 0;
const unsigned long REPORT_INTERVAL = 100; // the current yaw of the robot gets reported every 100 milliseconds

int ena = 5, in1 = 6, in2 = 7, in3 = 8, in4 = 9, enb = 10;


bool turningDone = false;

int echoPin = 12;
int trigPin = 11;

void i2cBusRecovery() {
  pinMode(A4, INPUT_PULLUP);              // SDA
  pinMode(A5, OUTPUT);                    // SCL
  for (uint8_t i = 0; i < 9 && digitalRead(A4) == LOW; i++) {
    digitalWrite(A5, LOW);  delayMicroseconds(5);
    digitalWrite(A5, HIGH); delayMicroseconds(5);
  }
}



bool isIMUConnected(byte address) {
  Wire.beginTransmission(address);
  byte error = Wire.endTransmission();
  return (error == 0); // 0 means the device acknowledged the transmission
}


void setup() {

  wdt_disable();
  stop_motor();

  pinMode(ena, OUTPUT); pinMode(in1, OUTPUT); pinMode(in2, OUTPUT);
  pinMode(in3, OUTPUT); pinMode(in4, OUTPUT); pinMode(enb, OUTPUT);

  // pinMode(trigPin, OUTPUT); pinMode(echoPin, INPUT);

  Wire.begin();

  i2cBusRecovery();
  #ifdef WIRE_TIMEOUT
    Wire.setWireTimeout(3000, true);
  #endif
  Serial.begin(9600);
  while (!Serial);

  Wire.beginTransmission(MPU);
  Wire.write(0x6B);
  Wire.write(0);
  Wire.endTransmission(true);

  Serial.println("Calibrating gyro... keep robot still.");
  long sum_gx = 0, sum_gy = 0, sum_gz = 0;
  const int samples = 500;
  for (int i = 0; i < samples; i++) {
    readRawData();
    sum_gx += raw_gx;
    sum_gy += raw_gy;
    sum_gz += raw_gz;
    delay(3);
  }
  gx_offset = (float)sum_gx / samples;
  gy_offset = (float)sum_gy / samples;
  gz_offset = (float)sum_gz / samples;
  Serial.println("Calibration complete.");

  if(isIMUConnected(MPU)){
    Serial.println("IMU is connected");
  } else {
    Serial.println("IMU is not connected");
  }

  prev_time = millis();

  wdt_enable(WDTO_500MS);
}

void loop() {

  wdt_reset(); // if ever the arduino gets stuck, it would get reset

  readRawData();
  handleSerialMessage();

  float gz = (raw_gz - gz_offset) / 131.0; // deg/s

  unsigned long current_time = millis();
  dt = (current_time - prev_time) / 1000.0;
  prev_time = current_time;

  yaw -= gz * dt;

  if (current_time - last_report_time >= REPORT_INTERVAL) {
    Serial.print("YAW:"); Serial.println(yaw);
    last_report_time = current_time;

  } if (robot_state == TURNING) {
    float error = target_yaw - yaw;

    if (abs(error) <= TURNING_TOLERANCE) {
      stop_motor();
      robot_state = IDLE;
      Serial.println("DONE TURNING");

    } else {
      if (error > 0) turnLeft(); else turnRight();
    }

  // Moving forward logic

  } else if(robot_state == MOVING_FORWARD) {

      float time_since_move_start = (current_time - move_start_time) / 1000.0; // in seconds
      float distance_traveled = speed * time_since_move_start; // in centimeters
      
      if (distance_traveled >= desired_distance_to_travel) {
        stop_motor();
        robot_state = IDLE;
        Serial.println("DONE MOVING FORWARD");
      } else {
        goForward();
      }
    }
  }

void turnRight() {
  digitalWrite(in1, HIGH);
  digitalWrite(in2, LOW);
  digitalWrite(in3, LOW);
  digitalWrite(in4, HIGH);
  analogWrite(ena, 100);
  analogWrite(enb, 100);
}

void turnLeft() {
  digitalWrite(in1, LOW);
  digitalWrite(in2, HIGH);
  digitalWrite(in3, HIGH);
  digitalWrite(in4, LOW);
  analogWrite(ena, 100);
  analogWrite(enb, 100);
}

void goForward() {
  digitalWrite(in1, HIGH);
  digitalWrite(in2, LOW);
  digitalWrite(in3, HIGH);
  digitalWrite(in4, LOW);
  analogWrite(ena, 120);
  analogWrite(enb, 120);
}

void goBackward() {
  digitalWrite(in1, LOW);
  digitalWrite(in2, HIGH);
  digitalWrite(in3, LOW);
  digitalWrite(in4, HIGH);
  analogWrite(ena, 120);
  analogWrite(enb, 120);
}

void stop_motor() {
  digitalWrite(in1, LOW);
  digitalWrite(in2, LOW);
  digitalWrite(in3, LOW);
  digitalWrite(in4, LOW);
}

void readRawData() {
  Wire.beginTransmission(MPU);
  Wire.write(0x3B);
  Wire.endTransmission(false);
  Wire.requestFrom(MPU, 14, true);

  raw_ax = Wire.read() << 8 | Wire.read();
  raw_ay = Wire.read() << 8 | Wire.read();
  raw_az = Wire.read() << 8 | Wire.read();
  temp   = Wire.read() << 8 | Wire.read();
  raw_gx = Wire.read() << 8 | Wire.read();
  raw_gy = Wire.read() << 8 | Wire.read();
  raw_gz = Wire.read() << 8 | Wire.read();
}

void clampAngle(float angle){
  while (angle > 180) angle -= 360;   // always turn the short way
  while (angle < -180) angle += 360;
}

void handleSerialMessage() {

  if(Serial.available() > 0) {
    String message = Serial.readStringUntil('\n');
    message.trim();

    if (message.startsWith("TURN") && robot_state == IDLE) {

      desired_angle_change = message.substring(5).toFloat(); // Extract the desired angle change from the message

      target_yaw = yaw + desired_angle_change; // Set the target yaw based on the current yaw and the desired change
      

      robot_state = TURNING;

      Serial.println("TARGET: " + String(target_yaw));
    } else if (message.startsWith("GO FORWARD") && robot_state == IDLE) {

        desired_distance_to_travel = message.substring(11).toFloat();
        move_start_time = millis();
        robot_state = MOVING_FORWARD;
    }
  }
}
