-- seed.sql — демо-данные для учебного сервера (база app).
-- Выполняется от имени postgres в entrypoint.sh, если таблицы users нет
-- или она пуста. Детерминированность не требуется: random() даёт
-- немного разные данные при каждом посеве.

-- Пользователи портала бонусов
CREATE TABLE IF NOT EXISTS users (
    id           serial PRIMARY KEY,
    name         text,
    email        text UNIQUE,
    is_test      boolean DEFAULT false,
    bonus_points integer DEFAULT 0,
    created_at   timestamptz DEFAULT now()
);

-- Заказы пользователей
CREATE TABLE IF NOT EXISTS orders (
    id         serial PRIMARY KEY,
    user_id    integer REFERENCES users(id),
    product    text,
    amount     numeric(10,2),
    status     text,
    created_at timestamptz DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 12 тестовых пользователей: test_user_N, бонусы равномерно от 100 до 500
-- (100 + (n-1)*400/11 -> 100, 136, 172, ..., 500)
INSERT INTO users (name, email, is_test, bonus_points)
SELECT
    'test_user_' || n,
    'test_user_' || n || '@example.com',
    true,
    100 + ((n - 1) * 400) / 11
FROM generate_series(1, 12) AS n;

-- ---------------------------------------------------------------------------
-- 48 обычных пользователей с русскими именами.
-- Два массива идут парами: имя -> транслитерация для email.
-- Email вида first_last_N@example.com, где N — порядковый номер в списке.
WITH data AS (
    SELECT *
    FROM unnest(
        ARRAY[
            'Иван Петров',
            'Мария Смирнова',
            'Алексей Козлов',
            'Ольга Иванова',
            'Дмитрий Соколов',
            'Анна Кузнецова',
            'Сергей Попов',
            'Елена Васильева',
            'Андрей Новиков',
            'Татьяна Морозова',
            'Владимир Фёдоров',
            'Наталья Михайлова',
            'Александр Алексеев',
            'Светлана Павлова',
            'Михаил Семёнов',
            'Ирина Голубева',
            'Николай Виноградов',
            'Людмила Богданова',
            'Павел Воробьёв',
            'Галина Зайцева',
            'Виктор Белозёров',
            'Оксана Филатова',
            'Игорь Тарасов',
            'Вера Комарова',
            'Артём Крылов',
            'Юлия Дмитриева',
            'Роман Макаров',
            'Надежда Орлова',
            'Геннадий Киселёв',
            'Валентина Ковалёва',
            'Станислав Ефимов',
            'Ксения Гусева',
            'Вячеслав Денисов',
            'Марина Титова',
            'Эдуард Лебедев',
            'Дарья Куликова',
            'Олег Самойлов',
            'Полина Ильина',
            'Тимур Ершов',
            'Алина Сидорова',
            'Валерий Гаврилов',
            'Регина Сафина',
            'Константин Жуков',
            'Алиса Белова',
            'Руслан Никитин',
            'Жанна Егорова',
            'Аркадий Зотов',
            'Виктория Панова'
        ],
        ARRAY[
            'ivan_petrov',
            'maria_smirnova',
            'aleksey_kozlov',
            'olga_ivanova',
            'dmitry_sokolov',
            'anna_kuznetsova',
            'sergey_popov',
            'elena_vasileva',
            'andrey_novikov',
            'tatyana_morozova',
            'vladimir_fedorov',
            'natalya_mikhailova',
            'aleksandr_alekseev',
            'svetlana_pavlova',
            'mikhail_semyonov',
            'irina_golubeva',
            'nikolay_vinogradov',
            'lyudmila_bogdanova',
            'pavel_vorobyov',
            'galina_zaytseva',
            'viktor_belozerov',
            'oksana_filatova',
            'igor_tarasov',
            'vera_komarova',
            'artem_krylov',
            'yuliya_dmitrieva',
            'roman_makarov',
            'nadezhda_orlova',
            'gennadiy_kiselev',
            'valentina_kovaleva',
            'stanislav_efimov',
            'kseniya_guseva',
            'vyacheslav_denisov',
            'marina_titova',
            'eduard_lebedev',
            'darya_kulikova',
            'oleg_samoylov',
            'polina_ilina',
            'timur_ershov',
            'alina_sidorova',
            'valeriy_gavrilov',
            'regina_safina',
            'konstantin_zhukov',
            'alisa_belova',
            'ruslan_nikitin',
            'zhanna_egorova',
            'arkadiy_zotov',
            'viktoriya_panova'
        ]
    ) WITH ORDINALITY AS t(name, slug, idx)
)
INSERT INTO users (name, email, is_test, bonus_points)
SELECT
    name,
    slug || '_' || idx || '@example.com',
    false,
    (random() * 300)::int        -- небольшой случайный стартовый баланс
FROM data;

-- ---------------------------------------------------------------------------
-- 240 заказов через INSERT ... SELECT по generate_series.
-- Статус распределяется по ОДНОМУ random() на строку, чтобы доли были
-- честными: paid ~35%, shipped ~20%, new ~20%, cancelled ~15%, refunded ~10%.
-- Сумма 500..20000, дата — случайные последние 90 дней.
INSERT INTO orders (user_id, product, amount, status, created_at)
SELECT
    user_id,
    product,
    amount,
    CASE
        WHEN r < 0.35 THEN 'paid'
        WHEN r < 0.55 THEN 'shipped'
        WHEN r < 0.75 THEN 'new'
        WHEN r < 0.90 THEN 'cancelled'
        ELSE 'refunded'
    END,
    now() - (r2 * 90) * interval '1 day'
FROM (
    SELECT
        (1 + floor(random() * 60))::int                     AS user_id,  -- пользователи 1..60
        (ARRAY[
            'Утренний вебинар',
            'Конференция M-Social',
            'Корпоратив',
            'Кастомный проект',
            'Подписка Premium'
        ])[1 + floor(random() * 5)::int]                    AS product,
        round((500 + random() * 19500)::numeric, 2)         AS amount,   -- 500.00..20000.00
        random()                                            AS r,        -- для распределения статусов
        random()                                            AS r2        -- для случайного возраста заказа
    FROM generate_series(1, 240) AS g(i)
) s;
