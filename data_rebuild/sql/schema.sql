SET FOREIGN_KEY_CHECKS=0;
DROP TABLE IF EXISTS fact_order_detail;
DROP TABLE IF EXISTS fact_order;
DROP TABLE IF EXISTS dim_promotion;
DROP TABLE IF EXISTS dim_store;
DROP TABLE IF EXISTS dim_product;
DROP TABLE IF EXISTS dim_user;
SET FOREIGN_KEY_CHECKS=1;

CREATE TABLE dim_user (
 user_id VARCHAR(32) PRIMARY KEY, user_name VARCHAR(64) NOT NULL, gender VARCHAR(10) NOT NULL,
 age INT NOT NULL, city VARCHAR(64) NOT NULL, province VARCHAR(64) NOT NULL,
 user_level VARCHAR(32) NOT NULL, register_channel VARCHAR(32) NOT NULL,
 created_time DATETIME NOT NULL, KEY idx_city_level(city,user_level)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE dim_product (
 product_id VARCHAR(32) PRIMARY KEY, product_name VARCHAR(128) NOT NULL,
 category_level1 VARCHAR(64) NOT NULL, category_level2 VARCHAR(64) NOT NULL,
 brand VARCHAR(64) NOT NULL, market_price DECIMAL(10,2) NOT NULL, cost_price DECIMAL(10,2) NOT NULL,
 KEY idx_cat1_brand(category_level1,brand)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE dim_store (
 store_id VARCHAR(32) PRIMARY KEY, store_name VARCHAR(128) NOT NULL, channel_type VARCHAR(32) NOT NULL,
 region VARCHAR(32) NOT NULL, city VARCHAR(64) NOT NULL, manager_name VARCHAR(64) NOT NULL,
 opened_date DATE NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE dim_promotion (
 promo_id VARCHAR(32) PRIMARY KEY, promo_name VARCHAR(128) NOT NULL, promo_type VARCHAR(32) NOT NULL,
 discount_rate DECIMAL(4,2) NOT NULL DEFAULT 1.00
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE fact_order (
 order_sn VARCHAR(32) PRIMARY KEY, user_id VARCHAR(32) NOT NULL, store_id VARCHAR(32) NOT NULL,
 promo_id VARCHAR(32) NOT NULL, total_sku_count INT NOT NULL, total_item_quantity INT NOT NULL,
 original_amount DECIMAL(12,2) NOT NULL, discount_amount DECIMAL(12,2) NOT NULL,
 pay_amount DECIMAL(12,2) NOT NULL, order_status VARCHAR(32) NOT NULL, pay_time DATETIME NOT NULL,
 cancel_time DATETIME NULL, KEY idx_user_time(user_id,pay_time), KEY idx_status_time(order_status,pay_time),
 CONSTRAINT fk_order_user FOREIGN KEY(user_id) REFERENCES dim_user(user_id),
 CONSTRAINT fk_order_store FOREIGN KEY(store_id) REFERENCES dim_store(store_id),
 CONSTRAINT fk_order_promo FOREIGN KEY(promo_id) REFERENCES dim_promotion(promo_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE fact_order_detail (
 detail_id BIGINT AUTO_INCREMENT PRIMARY KEY, order_sn VARCHAR(32) NOT NULL, product_id VARCHAR(32) NOT NULL,
 buy_quantity INT NOT NULL, unit_price DECIMAL(10,2) NOT NULL, unit_cost DECIMAL(10,2) NOT NULL,
 total_sales_amount DECIMAL(12,2) NOT NULL, total_cost_amount DECIMAL(12,2) NOT NULL,
 gross_profit DECIMAL(12,2) NOT NULL, KEY idx_product_sales(product_id,total_sales_amount),
 CONSTRAINT fk_detail_order FOREIGN KEY(order_sn) REFERENCES fact_order(order_sn),
 CONSTRAINT fk_detail_product FOREIGN KEY(product_id) REFERENCES dim_product(product_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
